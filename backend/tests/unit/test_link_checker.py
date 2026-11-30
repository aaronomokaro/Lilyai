"""Link checking for the law library, against a fake server (no network)."""

from collections import Counter

import httpx
import pytest

from app.services.law_parsing import citation_link, format_citation
from app.services.link_checker import (
    LINK_BROKEN,
    LINK_OK,
    LINK_REDIRECTED,
    LinkChecker,
    extract_anchors,
)

BASE = "https://www.legislation.gov.uk/ukpga/1994/23"
GOV = "https://www.gov.uk/guidance/vat-guide-notice-700"


def make_checker(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    kw.setdefault("rate_per_host", 1000)
    kw.setdefault("backoff_base", 0)
    return client, LinkChecker(client, **kw)


async def run(handler, urls, **kw):
    client, checker = make_checker(handler, **kw)
    async with client:
        return await checker.check(urls), checker


@pytest.mark.asyncio
async def test_ok_and_404():
    def handler(req):
        return httpx.Response(404 if req.url.path.endswith("/99") else 200)

    res, _ = await run(handler, [f"{BASE}/section/1", f"{BASE}/section/99"])
    assert res[f"{BASE}/section/1"].status == LINK_OK
    broken = res[f"{BASE}/section/99"]
    assert broken.status == LINK_BROKEN
    assert broken.http_status == 404


@pytest.mark.asyncio
async def test_head_not_supported_falls_back_to_get():
    seen = []

    def handler(req):
        seen.append(req.method)
        return httpx.Response(405 if req.method == "HEAD" else 200)

    res, _ = await run(handler, [f"{BASE}/section/1"])
    assert res[f"{BASE}/section/1"].status == LINK_OK
    assert seen == ["HEAD", "GET"]


@pytest.mark.asyncio
async def test_retries_429_then_succeeds():
    calls = Counter()

    def handler(req):
        calls[str(req.url)] += 1
        if calls[str(req.url)] < 3:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200)

    res, checker = await run(handler, [f"{BASE}/section/1"])
    assert res[f"{BASE}/section/1"].status == LINK_OK
    assert checker.requests_made == 3


@pytest.mark.asyncio
async def test_persistent_5xx_is_broken_after_max_attempts():
    res, checker = await run(
        lambda req: httpx.Response(503), [f"{BASE}/section/1"], max_attempts=3
    )
    r = res[f"{BASE}/section/1"]
    assert r.status == LINK_BROKEN and r.http_status == 503
    assert checker.requests_made == 3


@pytest.mark.asyncio
async def test_network_error_is_broken_not_raised():
    def handler(req):
        raise httpx.ConnectError("boom")

    res, _ = await run(handler, [f"{BASE}/section/1"], max_attempts=2)
    r = res[f"{BASE}/section/1"]
    assert r.status == LINK_BROKEN and "network error" in r.detail


@pytest.mark.asyncio
async def test_unexpected_redirect_is_reported_with_codes():
    def handler(req):
        if req.url.path.endswith("/section/7"):
            return httpx.Response(301, headers={"Location": f"{BASE}/contents"})
        return httpx.Response(200)

    res, _ = await run(handler, [f"{BASE}/section/7"])
    r = res[f"{BASE}/section/7"]
    assert r.status == LINK_REDIRECTED
    assert r.redirect_status == 301 and r.http_status == 200
    assert r.final_url == f"{BASE}/contents"


@pytest.mark.asyncio
async def test_trivial_redirect_is_ok():
    def handler(req):
        if req.url.scheme == "http" or not req.url.path.endswith("/"):
            return httpx.Response(301, headers={"Location": f"{BASE}/section/1/"})
        return httpx.Response(200)

    res, _ = await run(
        handler, [f"http://www.legislation.gov.uk/ukpga/1994/23/section/1"]
    )
    assert (
        res["http://www.legislation.gov.uk/ukpga/1994/23/section/1"].status == LINK_OK
    )


@pytest.mark.asyncio
async def test_redirect_to_404_is_broken():
    def handler(req):
        if req.url.path.endswith("/old"):
            return httpx.Response(302, headers={"Location": "/gone"})
        return httpx.Response(404)

    res, _ = await run(handler, [f"{BASE}/old"])
    r = res[f"{BASE}/old"]
    assert r.status == LINK_BROKEN and r.redirect_status == 302 and r.http_status == 404


@pytest.mark.asyncio
async def test_anchors_checked_and_page_fetched_once():
    calls = Counter()
    page = '<h3 id="para2-1">2.1</h3><h3 id="para2-2">2.2</h3>'

    def handler(req):
        calls[(req.method, req.url.path)] += 1
        return httpx.Response(200, text=page)

    urls = [f"{GOV}#para2-1", f"{GOV}#para2-2", f"{GOV}#para9-9", f"{GOV}#para2-1"]
    res, _ = await run(handler, urls)
    assert res[f"{GOV}#para2-1"].status == LINK_OK
    assert res[f"{GOV}#para2-2"].status == LINK_OK
    missing = res[f"{GOV}#para9-9"]
    assert (
        missing.status == LINK_BROKEN and "anchor #para9-9 not found" in missing.detail
    )
    # One GET for the page, no matter how many anchors point into it.
    assert calls == Counter({("GET", "/guidance/vat-guide-notice-700"): 1})


@pytest.mark.asyncio
async def test_deduplicates_urls():
    calls = Counter()

    def handler(req):
        calls[str(req.url)] += 1
        return httpx.Response(200)

    urls = [f"{BASE}/section/1"] * 5 + [f"{BASE}/section/2"]
    res, checker = await run(handler, urls)
    assert set(res) == {f"{BASE}/section/1", f"{BASE}/section/2"}
    assert checker.requests_made == 2


@pytest.mark.asyncio
async def test_throttle_spaces_requests_per_host():
    import time

    def handler(req):
        return httpx.Response(200)

    urls = [f"{BASE}/section/{i}" for i in range(5)]
    t0 = time.monotonic()
    await run(handler, urls, rate_per_host=20)  # 50ms apart
    assert time.monotonic() - t0 >= 0.18  # 4 gaps of ~50ms


def test_extract_anchors():
    assert extract_anchors("<h2 id=\"a\">x</h2><a name='b'></a>") == {"a", "b"}


# --------------------------------------------------------------------------- #
# Citations never show a broken link
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "status,expected_link",
    [("ok", True), ("broken", False), ("redirected", False), (None, False)],
)
def test_citation_link_only_for_verified_links(status, expected_link):
    payload = {
        "reference": "VAT Act 1994, s.30(2)",
        "url": f"{BASE}/section/30/2",
        "link_status": status,
    }
    assert (citation_link(payload) is not None) is expected_link
    citation = format_citation(payload)
    if expected_link:
        assert citation == f"[VAT Act 1994, s.30(2)]({BASE}/section/30/2)"
    else:
        assert citation == "VAT Act 1994, s.30(2)"


# --------------------------------------------------------------------------- #
# legislation.gov.uk: subsection URL -> parent page + anchor
# --------------------------------------------------------------------------- #


def _legislation_like(section_html: str):
    calls = Counter()

    def handler(req):
        calls[(req.method, req.url.path)] += 1
        path = req.url.path
        if path.startswith("/ukpga/1994/23/section/6/"):
            sub = path.rsplit("/", 1)[1]
            return httpx.Response(
                303, headers={"Location": f"/ukpga/1994/23/section/6#section-6-{sub}"}
            )
        if path == "/ukpga/1994/23/section/6":
            return httpx.Response(200, text=section_html)
        return httpx.Response(404)

    return handler, calls


@pytest.mark.asyncio
async def test_parent_anchor_redirect_is_ok_when_anchor_exists():
    handler, calls = _legislation_like(
        '<div id="section-6-1"></div><div id="section-6-4"></div>'
    )
    urls = [f"{BASE}/section/6/1", f"{BASE}/section/6/4"]
    res, _ = await run(handler, urls)
    for u in urls:
        assert res[u].status == LINK_OK
        assert res[u].expected_redirect and res[u].redirect_status == 303
    # Parent page fetched with GET exactly once for both subsections.
    assert calls[("GET", "/ukpga/1994/23/section/6")] == 1


@pytest.mark.asyncio
async def test_parent_anchor_redirect_with_missing_anchor_is_broken():
    handler, _ = _legislation_like('<div id="section-6-1"></div>')
    res, _ = await run(handler, [f"{BASE}/section/6/9"])
    r = res[f"{BASE}/section/6/9"]
    assert r.status == LINK_BROKEN
    assert "anchor #section-6-9 is missing" in r.detail


@pytest.mark.asyncio
async def test_redirect_to_unrelated_page_with_anchor_is_still_redirected():
    def handler(req):
        if req.url.path.endswith("/section/7/1"):
            return httpx.Response(
                303, headers={"Location": "/ukpga/2020/1/section/2#x"}
            )
        return httpx.Response(200, text='<p id="x"></p>')

    res, _ = await run(handler, [f"{BASE}/section/7/1"])
    assert res[f"{BASE}/section/7/1"].status == LINK_REDIRECTED


@pytest.mark.asyncio
async def test_stalled_request_hits_deadline_and_is_reported_not_hung():
    import asyncio

    async def handler(req):
        await asyncio.sleep(10)  # e.g. a stuck DNS lookup
        return httpx.Response(200)

    res, checker = await run(
        handler, [f"{BASE}/section/1"], max_attempts=2, request_deadline=0.05
    )
    r = res[f"{BASE}/section/1"]
    assert r.status == LINK_BROKEN and "network error" in r.detail
    assert checker.requests_made == 2
