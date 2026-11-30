"""
Ingest the official UK law library into the `law_library` Qdrant collection.

Sources:
  - VAT Act 1994 (sections and all Schedules) from legislation.gov.uk's XML API
  - VAT Regulations 1995 (SI 1995/2518) from legislation.gov.uk's XML API
  - Finance Act 2008, Sch. 41 (penalties for failure to notify) and Finance
    Act 2009, Schs. 53 and 54 (late payment and repayment interest): only
    those Schedules, from legislation.gov.uk's XML API
  - VAT (Input Tax) Order 1992 (SI 1992/3222) from legislation.gov.uk's XML API
  - HMRC VAT Notices 700, 700/1 (and its supplement) and 700/65 from the
    GOV.UK Content API
  - HMRC internal manuals VIT, VBNB, VFOOD and VATREC from the GOV.UK Content
    API, crawled page by page (throttled per host)

Safe to re-run: point IDs are derived from each piece's reference, unchanged
pieces are not re-embedded, and pieces that have disappeared from a source are
deleted.

Every generated URL is checked (de-duplicated, throttled per host). Each piece
stores link_status ("ok" | "broken" | "redirected") and link_checked (date).
If any link is broken the run still completes, then exits with status 2 and
lists every broken link, so nothing broken is hidden. The dry run does the same
checks and reports, but embeds and writes nothing.

Exit codes: 0 all good; 1 aborted (parse/fetch problem, nothing written);
2 completed but some links are broken.

Usage (from backend/):
  python scripts/ingest_law_library.py --dry-run          # fetch + parse only
  python scripts/ingest_law_library.py                    # full ingest
  python scripts/ingest_law_library.py --source govuk     # one source only
  python scripts/ingest_law_library.py --source legislation --doc fa2008_sch41
      # one legislation document only (repeat --doc for several)
  python scripts/ingest_law_library.py --dry-run --from-dir DIR
      # parse previously saved files instead of fetching (vat_act.xml,
      # vat_regs.xml, n700.json, n7001.json, n7001s.json, n70065.json,
      # manual_<code>.json, as written by --save-dir); links are still checked
"""

import argparse
import asyncio
import json
import logging
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.law_parsing import (  # noqa: E402
    LINK_FIELDS,
    SOURCE_GOVUK,
    SOURCE_LEGISLATION,
    LawPiece,
    manual_doc_key,
    normalise,
    notice_doc_key,
    parse_finance_act_2008_sch41,
    parse_finance_act_2009_sch53,
    parse_finance_act_2009_sch54,
    parse_govuk_notice,
    parse_manual_page,
    parse_vat_act,
    parse_vat_input_tax_order,
    parse_vat_regulations,
)
from app.services.link_checker import (  # noqa: E402
    LINK_BROKEN,
    LINK_OK,
    LINK_REDIRECTED,
    HostThrottle,
    LinkChecker,
    LinkResult,
)

log = logging.getLogger("ingest_law_library")

# A generic client name; no personal or project details are sent.
USER_AGENT = "law-library-ingest/1.0"

LEGISLATION = [
    # (name, XML data URL, parser, saved-file name for --from-dir/--save-dir)
    (
        "VAT Act 1994",
        "https://www.legislation.gov.uk/ukpga/1994/23/data.xml",
        parse_vat_act,
        "vat_act.xml",
    ),
    (
        "VAT Regulations 1995 (SI 1995/2518)",
        "https://www.legislation.gov.uk/uksi/1995/2518/data.xml",
        parse_vat_regulations,
        "vat_regs.xml",
    ),
    # Only these Schedules of the Finance Acts, fetched as schedule documents.
    (
        "Finance Act 2008, Sch. 41 (penalties for failure to notify)",
        "https://www.legislation.gov.uk/ukpga/2008/9/schedule/41/data.xml",
        parse_finance_act_2008_sch41,
        "fa2008_sch41.xml",
    ),
    (
        "Finance Act 2009, Sch. 53 (late payment interest)",
        "https://www.legislation.gov.uk/ukpga/2009/10/schedule/53/data.xml",
        parse_finance_act_2009_sch53,
        "fa2009_sch53.xml",
    ),
    (
        "Finance Act 2009, Sch. 54 (repayment interest)",
        "https://www.legislation.gov.uk/ukpga/2009/10/schedule/54/data.xml",
        parse_finance_act_2009_sch54,
        "fa2009_sch54.xml",
    ),
    (
        "VAT (Input Tax) Order 1992 (SI 1992/3222)",
        "https://www.legislation.gov.uk/uksi/1992/3222/data.xml",
        parse_vat_input_tax_order,
        "input_tax_order.xml",
    ),
]
MANUALS = [
    # (section-id prefix, GOV.UK slug under /hmrc-internal-manuals/, citation name)
    ("VIT", "vat-input-tax", "HMRC VAT Input Tax manual"),
    ("VBNB", "vat-business-non-business", "HMRC VAT Business/Non-Business manual"),
    ("VFOOD", "vat-food", "HMRC VAT Food manual"),
    ("VATREC", "vat-trader-records", "HMRC VAT Traders' Records manual"),
]
GOVUK_CONTENT_API = "https://www.gov.uk/api/content"
NOTICES = [
    # (notice number, GOV.UK path, saved-file name for --from-dir)
    ("700", "/guidance/vat-guide-notice-700", "n700.json"),
    # 700/1 is a "publication": its text lives in this HTML attachment.
    (
        "700/1",
        "/government/publications/vat-notice-7001-should-i-be-registered-for-vat"
        "/vat-notice-7001-should-i-be-registered-for-vat",
        "n7001.json",
    ),
    # The supplement (registration and deregistration thresholds, current and
    # previous) is a second HTML attachment of the same publication.
    (
        "700/1 supplement",
        "/government/publications/vat-notice-7001-should-i-be-registered-for-vat"
        "/vat-notice-7001-supplement--2",
        "n7001s.json",
    ),
    ("700/65", "/guidance/business-entertainment-and-vat-notice-70065", "n70065.json"),
]

# Refuse to delete more than this share of a document's stored pieces in one
# run. A big drop almost always means the source format changed and parsing
# broke, not that half the law was repealed overnight.
MAX_SHRINK = 0.5

EMBED_CONCURRENCY = 10
EMBED_RETRIES = 5

LINK_CHECK_RATE_PER_HOST = 3.0  # requests per second, per host
CRAWL_RATE_PER_HOST = 3.0  # fetching manual pages: same courtesy limit


# --------------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------------- #


async def fetch(client: httpx.AsyncClient, url: str) -> httpx.Response:
    for attempt in range(1, 5):
        try:
            resp = await client.get(url)
            if resp.status_code == 200:
                return resp
            if resp.status_code not in (429, 500, 502, 503, 504):
                resp.raise_for_status()
            wait = int(resp.headers.get("Retry-After", 0)) or 2**attempt
            log.warning("GET %s -> %s, retrying in %ss", url, resp.status_code, wait)
        except httpx.TransportError as e:
            wait = 2**attempt
            log.warning("GET %s failed (%s), retrying in %ss", url, e, wait)
        await asyncio.sleep(wait)
    raise RuntimeError(f"Giving up on {url}")


class Fetcher:
    """GET with retries (see fetch) plus per-host throttling for crawls."""

    def __init__(self, client: httpx.AsyncClient, rate_per_host: float):
        self.client = client
        self.throttle = HostThrottle(rate_per_host, max_in_flight=4)
        self.requests = 0

    async def get(self, url: str) -> httpx.Response:
        host = urlsplit(url).netloc
        async with self.throttle.semaphore(host):
            await self.throttle.wait_turn(host)
            self.requests += 1
            return await fetch(self.client, url)


async def crawl_manual(fetcher: Fetcher, slug: str) -> dict:
    """
    Fetch a whole HMRC manual from the Content API: the manual's root, then
    every section page reachable through child_section_groups, breadth first.
    Returns {"root": {...}, "pages": [{...}, ...]}. Raises if any page fails,
    so a partial crawl can never cause stored pages to be deleted.
    """
    prefix = f"/hmrc-internal-manuals/{slug}"
    root = (await fetcher.get(f"{GOVUK_CONTENT_API}{prefix}")).json()

    def children(content: dict) -> List[str]:
        groups = content.get("details", {}).get("child_section_groups") or []
        return [
            c["base_path"]
            for g in groups
            for c in g.get("child_sections", [])
            if c.get("base_path", "").startswith(prefix + "/")
        ]

    seen, pages, failed = set(), [], []
    frontier = children(root)
    while frontier:
        batch = [bp for bp in dict.fromkeys(frontier) if bp not in seen]
        seen.update(batch)

        async def one(bp):
            try:
                return (await fetcher.get(f"{GOVUK_CONTENT_API}{bp}")).json()
            except Exception as e:  # noqa: BLE001 - reported below
                failed.append((bp, repr(e)))
                return None

        results = await asyncio.gather(*(one(bp) for bp in batch))
        frontier = []
        for content in results:
            if content is not None:
                pages.append(content)
                frontier.extend(children(content))
        log.info("  %s: %d pages fetched so far", slug, len(pages))
    if failed:
        raise RuntimeError(
            f"Manual {slug}: {len(failed)} page(s) could not be fetched: "
            + "; ".join(f"{bp} ({err})" for bp, err in failed)
        )
    return {"root": root, "pages": pages}


async def load_documents(
    sources: List[str],
    from_dir: Optional[Path],
    save_dir: Optional[Path] = None,
    only: Optional[List[str]] = None,
) -> List[tuple]:
    """
    Returns [(doc_key, source, [LawPiece])]. `only`: legislation documents to
    load, by saved-file name without ".xml" (e.g. "fa2008_sch41").
    """
    docs = []

    def save(name: str, data) -> None:
        if save_dir:
            save_dir.mkdir(parents=True, exist_ok=True)
            path = save_dir / name
            if isinstance(data, bytes):
                path.write_bytes(data)
            else:
                path.write_text(json.dumps(data, ensure_ascii=False))

    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=180.0, follow_redirects=True
    ) as client:
        fetcher = Fetcher(client, CRAWL_RATE_PER_HOST)

        if "legislation" in sources:
            for name, url, parser, filename in LEGISLATION:
                if only and filename.rsplit(".", 1)[0] not in only:
                    continue
                if from_dir:
                    xml = (from_dir / filename).read_bytes()
                else:
                    log.info("Fetching %s from legislation.gov.uk", name)
                    xml = (await fetcher.get(url)).content
                    save(filename, xml)
                pieces = parser(xml)
                docs.append(
                    (pieces[0].doc_key if pieces else name, SOURCE_LEGISLATION, pieces)
                )

        if "govuk" in sources:
            for number, path, filename in NOTICES:
                if from_dir:
                    content = json.loads((from_dir / filename).read_text())
                else:
                    log.info("Fetching VAT Notice %s from GOV.UK", number)
                    content = (await fetcher.get(GOVUK_CONTENT_API + path)).json()
                    save(filename, content)
                docs.append(
                    (
                        notice_doc_key(number),
                        SOURCE_GOVUK,
                        parse_govuk_notice(content, number),
                    )
                )

        if "manuals" in sources:
            for code, slug, cite in MANUALS:
                filename = f"manual_{code.lower()}.json"
                if from_dir:
                    crawl = json.loads((from_dir / filename).read_text())
                else:
                    log.info("Crawling HMRC manual %s (%s) from GOV.UK", code, slug)
                    crawl = await crawl_manual(fetcher, slug)
                    save(filename, crawl)
                manual_title = normalise(crawl["root"].get("title", cite))
                pieces = [
                    piece
                    for page in sorted(
                        crawl["pages"], key=lambda c: c["details"].get("section_id", "")
                    )
                    for piece in parse_manual_page(page, cite, code, manual_title)
                ]
                log.info(
                    "  %s: %d pages crawled -> %d pieces",
                    code,
                    len(crawl["pages"]),
                    len(pieces),
                )
                docs.append((manual_doc_key(code), SOURCE_GOVUK, pieces))
        if not from_dir:
            log.info("Fetched sources with %d requests", fetcher.requests)
    return docs


# --------------------------------------------------------------------------- #
# Embedding and storing
# --------------------------------------------------------------------------- #


async def embed_pieces(pieces: List[LawPiece]) -> List[List[float]]:
    from app.services.embedding_service import embed_single

    sem = asyncio.Semaphore(EMBED_CONCURRENCY)

    async def one(piece: LawPiece) -> List[float]:
        async with sem:
            for attempt in range(1, EMBED_RETRIES + 1):
                try:
                    vec = await embed_single(piece.embedding_text)
                    await asyncio.sleep(1 / EMBED_CONCURRENCY)
                    return vec
                except Exception as e:
                    if attempt == EMBED_RETRIES:
                        raise
                    # The Voyage circuit breaker opens for 30s after 3 failures.
                    wait = min(35, 2**attempt)
                    log.warning(
                        "Embedding %s failed (%s); retry in %ss",
                        piece.reference,
                        e,
                        wait,
                    )
                    await asyncio.sleep(wait)

    return await asyncio.gather(*(one(p) for p in pieces))


async def sync_document(
    client, doc_key: str, pieces: List[LawPiece], force: bool
) -> Counter:
    from app.services import qdrant_service as qs

    stats = Counter(pieces=len(pieces))
    existing = qs.get_law_payloads(client, doc_key)
    new_ids = {p.point_id for p in pieces}
    stale = [pid for pid in existing if pid not in new_ids]

    if existing and len(stale) > MAX_SHRINK * len(existing) and not force:
        raise RuntimeError(
            f"{doc_key}: would delete {len(stale)} of {len(existing)} stored pieces. "
            "This usually means parsing broke. Re-run with --force if it is genuine."
        )

    def without_link_fields(payload: dict) -> dict:
        return {k: v for k, v in payload.items() if k not in LINK_FIELDS}

    to_embed, metadata_only = [], []
    link_updates: dict = {}  # (link_status, link_checked) -> [point ids]
    for p in pieces:
        stored = existing.get(p.point_id)
        if stored is None or stored.get("content_hash") != p.content_hash:
            to_embed.append(p)
        elif without_link_fields(stored) != without_link_fields(p.payload()):
            metadata_only.append(p)  # e.g. last_updated changed; text did not
        elif any(stored.get(f) != getattr(p, f) for f in LINK_FIELDS):
            # Only the link check result/date changed: batch these by value.
            key = (p.link_status, p.link_checked)
            link_updates.setdefault(key, []).append(p.point_id)

    if to_embed:
        log.info("%s: embedding %d pieces", doc_key, len(to_embed))
        vectors = await embed_pieces(to_embed)
        qs.upsert_law_points(
            client,
            [
                {"id": p.point_id, "vector": v, "payload": p.payload()}
                for p, v in zip(to_embed, vectors)
            ],
        )
    for p in metadata_only:
        qs.overwrite_law_payload(client, p.point_id, p.payload())
    for (status, checked), ids in link_updates.items():
        qs.set_law_payload_fields(
            client, ids, {"link_status": status, "link_checked": checked}
        )
    qs.delete_law_points(client, stale)

    stats.update(
        embedded=len(to_embed),
        metadata_updated=len(metadata_only),
        unchanged=len(pieces) - len(to_embed) - len(metadata_only),
        deleted=len(stale),
    )
    return stats


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #


def log_summary(per_source: dict) -> None:
    for source, stats in per_source.items():
        details = ", ".join(f"{k} {v}" for k, v in stats.items() if k != "pieces")
        log.info(
            "%s: %d pieces%s",
            source,
            stats["pieces"],
            f" ({details})" if details else "",
        )


async def main(args) -> int:
    sources = (
        ["legislation", "govuk", "manuals"] if args.source == "all" else [args.source]
    )
    t0 = time.monotonic()
    docs = await load_documents(
        sources,
        Path(args.from_dir) if args.from_dir else None,
        Path(args.save_dir) if args.save_dir else None,
        args.doc,
    )
    if args.doc:
        found = {d[0] for d in docs}
        log.info("Only these documents: %s", ", ".join(sorted(found)) or "none")
        if not docs:
            log.error("--doc matched no legislation document: %s", args.doc)
            return 1

    for doc_key, _, pieces in docs:
        if not pieces:
            log.error("%s parsed to 0 pieces; aborting so nothing is deleted", doc_key)
            return 1
        ids = Counter(p.point_id for p in pieces)
        dupes = [pid for pid, n in ids.items() if n > 1]
        if dupes:
            log.error("%s has %d duplicate point IDs; aborting", doc_key, len(dupes))
            return 1

    print_piece_report(docs, args.show)

    all_pieces = [p for _, _, pieces in docs for p in pieces]
    results = await check_links(all_pieces, args.link_rate)
    checked_on = date.today().isoformat()
    for p in all_pieces:
        p.link_status = results[p.url].status
        p.link_checked = checked_on
    problems = print_link_report(all_pieces, results)

    if args.dry_run:
        log.info("Dry run: nothing embedded or written (%.1fs)", time.monotonic() - t0)
        return 2 if problems[LINK_BROKEN] else 0

    from app.services import qdrant_service as qs

    per_source: dict = {}
    client = qs.get_qdrant_client()
    qs.ensure_law_library_collection(client)
    for doc_key, source, pieces in docs:
        stats = await sync_document(client, doc_key, pieces, args.force)
        log.info("%s: %s", doc_key, dict(stats))
        per_source.setdefault(source, Counter()).update(stats)
    log_summary(per_source)
    log.info("Done in %.1fs", time.monotonic() - t0)

    if problems[LINK_BROKEN]:
        # Repeat the full list at the very end so it cannot be missed.
        log.error(
            "INGESTION FINISHED WITH %d BROKEN LINK(S). They are stored with "
            "link_status='broken' and will be cited without a link:",
            len(problems[LINK_BROKEN]),
        )
        for line in problems[LINK_BROKEN]:
            log.error("  %s", line)
        return 2
    return 0


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #


def print_piece_report(docs, show: int) -> None:
    by_source: dict = {}
    for _, source, pieces in docs:
        by_source.setdefault(source, []).extend(pieces)
    print()
    for source, pieces in by_source.items():
        longest = max(pieces, key=lambda p: len(p.text))
        print(
            f"=== {source}: {len(pieces)} pieces "
            f"(longest {len(longest.text)} chars: {longest.reference}"
            f"{f', part {longest.part}' if longest.part else ''})"
        )
        step = max(1, len(pieces) // show)
        for p in pieces[::step][:show]:
            snippet = " ".join(p.text.split())[:200]
            print(f"  - {p.reference}\n    {p.url}\n    {snippet}")
        print()
    print("Pieces per document:")
    for doc_key, source, pieces in docs:
        print(f"  {doc_key:<32} {len(pieces):>5}  ({source})")
    totals = Counter()
    for _, source, pieces in docs:
        totals[source] += len(pieces)
    for source, n in totals.items():
        print(f"  TOTAL {source:<26} {n:>5}")
    print(flush=True)


async def check_links(pieces: List[LawPiece], rate: float) -> dict:
    urls = list(dict.fromkeys(p.url for p in pieces))
    pages = {u.split("#", 1)[0] for u in urls}
    log.info(
        "Checking %d unique URLs (%d pages) at up to %.1f requests/s per host; "
        "this takes about %d minutes",
        len(urls),
        len(pages),
        rate,
        max(1, round(len(pages) / rate / 60)),
    )
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=30.0
    ) as client:
        checker = LinkChecker(client, rate_per_host=rate)
        results = await checker.check(urls)
    log.info("Link check made %d requests", checker.requests_made)
    return results


def print_link_report(pieces: List[LawPiece], results: dict) -> dict:
    """Print every non-ok link with its status code and the pieces that use it."""
    refs_by_url: dict = {}
    for p in pieces:
        refs = refs_by_url.setdefault(p.url, [])
        if p.reference not in refs:
            refs.append(p.reference)

    counts = Counter(r.status for r in results.values())
    print(
        f"\nLink check: {len(results)} unique URLs — "
        f"{counts[LINK_OK]} ok, {counts[LINK_REDIRECTED]} redirected, "
        f"{counts[LINK_BROKEN]} broken"
    )
    expected = sum(1 for r in results.values() if r.expected_redirect)
    print(
        f"  ({expected} of the ok links are legislation.gov.uk sub-provision URLs that "
        "redirect to their parent page with a #anchor; every one of those anchors "
        "was verified on the page)"
    )

    problems: dict = {LINK_BROKEN: [], LINK_REDIRECTED: []}
    for status in (LINK_BROKEN, LINK_REDIRECTED):
        bad = [r for r in results.values() if r.status == status]
        if not bad:
            continue
        print(f"\n{status.upper()} ({len(bad)}):")
        for r in bad:
            line = describe(r, refs_by_url[r.url])
            problems[status].append(line)
            print(f"  {line}")
    print(flush=True)
    return problems


def describe(r: LinkResult, refs: List[str]) -> str:
    code = r.http_status if r.http_status is not None else "no response"
    if r.redirect_status:
        code = f"{r.redirect_status} -> {code}"
    ref_text = "; ".join(refs)
    return f"[{code}] {ref_text} | {r.url} | {r.detail}"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--source",
        choices=["all", "legislation", "govuk", "manuals"],
        default="all",
        help="legislation = VAT Act, VAT Regulations, FA 2008 Sch. 41, FA 2009 "
        "Schs. 53-54, Input Tax Order; govuk = HMRC notices; "
        "manuals = HMRC internal manuals",
    )
    ap.add_argument(
        "--doc",
        action="append",
        choices=[f.rsplit(".", 1)[0] for _, _, _, f in LEGISLATION],
        help="only this legislation document (repeatable; use with "
        "--source legislation). Other documents are left untouched.",
    )
    ap.add_argument(
        "--save-dir",
        help="also save every fetched source file here (for --from-dir or fixtures)",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch and parse only; no embedding or writes",
    )
    ap.add_argument(
        "--from-dir",
        help="read saved source files from this directory instead of fetching",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help=f"allow deleting more than {int(MAX_SHRINK * 100)}%% of a document's pieces",
    )
    ap.add_argument(
        "--link-rate",
        type=float,
        default=LINK_CHECK_RATE_PER_HOST,
        help="link-check requests per second, per host",
    )
    ap.add_argument(
        "--show",
        type=int,
        default=5,
        help="example pieces to print per source",
    )
    return ap.parse_args(argv)


if __name__ == "__main__":
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    sys.exit(asyncio.run(main(parse_args())))
