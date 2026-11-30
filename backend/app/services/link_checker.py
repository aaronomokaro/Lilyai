"""
Polite, thorough link checking for the law library.

- Every URL is checked, but each page is requested only once: URLs are
  de-duplicated by page (the part before any "#fragment").
- Requests are throttled per host (default 3 per second, at most 4 in flight)
  so legislation.gov.uk and GOV.UK are not overloaded.
- HEAD first; GET if the server doesn't support HEAD.
- 429 / 5xx / network errors are retried with exponential backoff, honouring
  Retry-After.
- Redirects are followed one hop at a time so we can see where a link really
  ends up. A redirect that only changes trivia (http->https, trailing slash,
  host case) is "ok"; anything else is "redirected", with the final URL.
- Expected redirects: legislation.gov.uk serves each subsection as an anchor on
  its section's page, so /section/6/4 answers 303 -> /section/6#section-6-4.
  A redirect to a *parent* page of the same URL with a "#anchor" is treated
  as expected, and is "ok" only if that anchor really exists on the parent
  page (fetched once per parent). Any other change of page is "redirected".
- "#fragment" links: the server never sees the fragment, so a HEAD would pass
  even if the paragraph anchor had disappeared. For pages with fragment links we
  GET the page once and check every anchor exists. A missing anchor is "broken".

No settings or app imports, so it can be tested with httpx.MockTransport.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Dict, Iterable, Optional, Set
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

log = logging.getLogger(__name__)

LINK_OK = "ok"
LINK_BROKEN = "broken"
LINK_REDIRECTED = "redirected"
_PENDING_ANCHOR = (
    "pending-anchor"  # internal: parent-anchor redirect, anchor not yet verified
)

RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_REDIRECTS = 5


@dataclass
class LinkResult:
    url: str
    status: str  # ok | broken | redirected
    http_status: Optional[int] = None
    final_url: Optional[str] = None
    detail: str = ""
    redirect_status: Optional[int] = None  # e.g. 301, if the first response redirected
    expected_redirect: bool = False  # redirected to parent page + verified anchor


@dataclass
class _PageResult:
    status: str
    http_status: Optional[int]
    final_url: str
    detail: str = ""
    anchors: Optional[Set[str]] = None
    redirect_status: Optional[int] = None


def _normalise_for_compare(url: str) -> str:
    parts = urlsplit(url)
    scheme = "https" if parts.scheme in ("http", "https") else parts.scheme
    path = parts.path.rstrip("/") or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{scheme}://{parts.netloc.lower()}{path}{query}"


def _is_parent_anchor_redirect(original: str, final: str) -> bool:
    """/section/6/4 -> /section/6#section-6-4: same host, parent path, has an anchor."""
    page, frag = urldefrag(final)
    if not frag:
        return False
    o, f = urlsplit(_normalise_for_compare(original)), urlsplit(
        _normalise_for_compare(page)
    )
    return o.netloc == f.netloc and o.path.startswith(f.path.rstrip("/") + "/")


_ANCHOR_RE = re.compile(r"""\b(?:id|name)\s*=\s*["']([^"']+)["']""", re.I)


def extract_anchors(html: str) -> Set[str]:
    return set(_ANCHOR_RE.findall(html))


class _HostThrottle:
    """Spaces out request starts per host and caps requests in flight per host."""

    def __init__(self, rate_per_host: float, max_in_flight: int):
        self.interval = 1.0 / rate_per_host if rate_per_host > 0 else 0.0
        self.max_in_flight = max_in_flight
        self._next_start: Dict[str, float] = {}
        self._locks: Dict[str, asyncio.Lock] = {}
        self._sems: Dict[str, asyncio.Semaphore] = {}

    def semaphore(self, host: str) -> asyncio.Semaphore:
        if host not in self._sems:
            self._sems[host] = asyncio.Semaphore(self.max_in_flight)
        return self._sems[host]

    async def wait_turn(self, host: str) -> None:
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            start = max(now, self._next_start.get(host, 0.0))
            self._next_start[host] = start + self.interval
        delay = start - now
        if delay > 0:
            await asyncio.sleep(delay)


HostThrottle = _HostThrottle  # public name, also used to throttle crawls


class LinkChecker:
    def __init__(
        self,
        client: httpx.AsyncClient,
        rate_per_host: float = 3.0,
        max_in_flight_per_host: int = 4,
        max_attempts: int = 4,
        backoff_base: float = 2.0,
        max_backoff: float = 60.0,
        request_deadline: float = 90.0,
    ):
        self.client = client
        self.throttle = _HostThrottle(rate_per_host, max_in_flight_per_host)
        self.max_attempts = max_attempts
        self.backoff_base = backoff_base
        self.max_backoff = max_backoff
        # Hard cap on one request, including DNS resolution, which httpx's own
        # timeouts don't cover: a stalled resolver must not hang the whole run.
        self.request_deadline = request_deadline
        self.requests_made = 0

    async def _send_once(
        self, method: str, url: str, read_body: bool
    ) -> httpx.Response:
        req = self.client.build_request(method, url)
        resp = await self.client.send(req, stream=not read_body, follow_redirects=False)
        if read_body:
            await resp.aread()
        else:
            await resp.aclose()
        return resp

    async def _request(self, method: str, url: str, read_body: bool) -> httpx.Response:
        """One throttled request with retries. Never follows redirects itself."""
        host = urlsplit(url).netloc.lower()
        last_exc: Optional[Exception] = None
        resp: Optional[httpx.Response] = None
        for attempt in range(1, self.max_attempts + 1):
            async with self.throttle.semaphore(host):
                await self.throttle.wait_turn(host)
                self.requests_made += 1
                try:
                    resp = await asyncio.wait_for(
                        self._send_once(method, url, read_body),
                        timeout=self.request_deadline,
                    )
                    last_exc = None
                except asyncio.TimeoutError:
                    last_exc, resp = (
                        httpx.TimeoutException(
                            f"no response within {self.request_deadline:.0f}s"
                        ),
                        None,
                    )
                except httpx.TransportError as e:
                    last_exc, resp = e, None
            if resp is not None and resp.status_code not in RETRY_STATUSES:
                return resp
            if attempt == self.max_attempts:
                break
            wait = self.backoff_base * (2 ** (attempt - 1))
            if resp is not None and resp.headers.get("Retry-After", "").isdigit():
                wait = max(wait, float(resp.headers["Retry-After"]))
            wait = min(wait, self.max_backoff)
            why = f"HTTP {resp.status_code}" if resp is not None else repr(last_exc)
            log.warning(
                "%s %s -> %s; retry %d in %.1fs", method, url, why, attempt, wait
            )
            await asyncio.sleep(wait)
        if resp is not None:
            return resp
        raise last_exc  # type: ignore[misc]

    async def _fetch_following(self, url: str, need_body: bool) -> _PageResult:
        current = url
        first_redirect: Optional[int] = None
        for _ in range(MAX_REDIRECTS + 1):
            try:
                if need_body:
                    resp = await self._request("GET", current, read_body=True)
                else:
                    resp = await self._request("HEAD", current, read_body=False)
                    # HEAD not supported or mishandled (405, 501, or some other
                    # 4xx): confirm with GET before calling a link broken.
                    code = resp.status_code
                    if code == 501 or (400 <= code < 500 and code not in (410, 429)):
                        resp = await self._request("GET", current, read_body=False)
            except httpx.TransportError as e:
                return _PageResult(
                    LINK_BROKEN,
                    None,
                    current,
                    f"network error: {e!r}",
                    redirect_status=first_redirect,
                )

            code = resp.status_code
            if code in (301, 302, 303, 307, 308):
                first_redirect = first_redirect or code
                location = resp.headers.get("Location")
                if not location:
                    return _PageResult(
                        LINK_BROKEN, code, current, "redirect with no Location"
                    )
                current = urljoin(current, location)
                continue
            if 200 <= code < 300:
                anchors = extract_anchors(resp.text) if need_body else None
                if _normalise_for_compare(current) == _normalise_for_compare(url):
                    return _PageResult(
                        LINK_OK,
                        code,
                        current,
                        anchors=anchors,
                        redirect_status=first_redirect,
                    )
                if _is_parent_anchor_redirect(url, current):
                    return _PageResult(
                        _PENDING_ANCHOR,
                        code,
                        current,
                        f"redirects to {current}",
                        anchors,
                        redirect_status=first_redirect,
                    )
                return _PageResult(
                    LINK_REDIRECTED,
                    code,
                    current,
                    f"redirects to {current}",
                    anchors,
                    redirect_status=first_redirect,
                )
            detail = f"HTTP {code}" + (
                f" after redirect to {current}" if first_redirect else ""
            )
            return _PageResult(
                LINK_BROKEN, code, current, detail, redirect_status=first_redirect
            )
        return _PageResult(
            LINK_BROKEN,
            None,
            current,
            "too many redirects",
            redirect_status=first_redirect,
        )

    async def check(
        self, urls: Iterable[str], progress_every: int = 250
    ) -> Dict[str, LinkResult]:
        urls = list(dict.fromkeys(urls))  # de-duplicate, keep order
        pages: Dict[str, Set[str]] = {}
        for u in urls:
            page, frag = urldefrag(u)
            pages.setdefault(page, set())
            if frag:
                pages[page].add(frag)

        done = 0
        page_results: Dict[str, _PageResult] = {}

        async def one(page: str):
            nonlocal done
            page_results[page] = await self._fetch_following(
                page, need_body=bool(pages[page])
            )
            done += 1
            if progress_every and done % progress_every == 0:
                log.info("Checked %d / %d pages", done, len(pages))

        await asyncio.gather(*(one(p) for p in pages))

        # Phase 2: verify anchors for parent-page redirects, one GET per parent.
        parent_pages = {
            urldefrag(pr.final_url)[0]
            for pr in page_results.values()
            if pr.status == _PENDING_ANCHOR
        }
        parent_results: Dict[str, _PageResult] = {}
        if parent_pages:
            log.info("Verifying anchors on %d parent pages", len(parent_pages))

        async def parent(page: str):
            known = page_results.get(page)
            if known is not None and known.anchors is not None:
                parent_results[page] = known
            else:
                parent_results[page] = await self._fetch_following(page, need_body=True)

        await asyncio.gather(*(parent(p) for p in parent_pages))

        for page, pr in page_results.items():
            if pr.status != _PENDING_ANCHOR:
                continue
            target_page, anchor = urldefrag(pr.final_url)
            tr = parent_results[target_page]
            if tr.status != LINK_OK:
                page_results[page] = _PageResult(
                    LINK_BROKEN,
                    tr.http_status,
                    pr.final_url,
                    f"redirects to {pr.final_url}, which failed: {tr.detail or tr.status}",
                    redirect_status=pr.redirect_status,
                )
            elif tr.anchors is None or anchor not in tr.anchors:
                page_results[page] = _PageResult(
                    LINK_BROKEN,
                    pr.http_status,
                    pr.final_url,
                    f"redirects to {pr.final_url} but anchor #{anchor} is missing there",
                    redirect_status=pr.redirect_status,
                )
            else:
                page_results[page] = _PageResult(
                    LINK_OK,
                    pr.http_status,
                    pr.final_url,
                    f"expected redirect to {pr.final_url} (anchor verified)",
                    redirect_status=pr.redirect_status,
                )

        results: Dict[str, LinkResult] = {}
        for u in urls:
            page, frag = urldefrag(u)
            pr = page_results[page]
            if pr.status == LINK_BROKEN:
                results[u] = LinkResult(
                    u,
                    LINK_BROKEN,
                    pr.http_status,
                    pr.final_url,
                    pr.detail,
                    pr.redirect_status,
                )
            elif frag and pr.anchors is not None and frag not in pr.anchors:
                results[u] = LinkResult(
                    u,
                    LINK_BROKEN,
                    pr.http_status,
                    pr.final_url,
                    f"anchor #{frag} not found on page",
                    pr.redirect_status,
                )
            else:
                results[u] = LinkResult(
                    u,
                    pr.status,
                    pr.http_status,
                    pr.final_url,
                    pr.detail,
                    pr.redirect_status,
                    expected_redirect=pr.detail.startswith("expected redirect"),
                )
        return results
