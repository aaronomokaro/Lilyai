"""The ingestion script's manual crawler, against a fake GOV.UK Content API."""

import importlib.util
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ingest_law_library.py"
spec = importlib.util.spec_from_file_location("ingest_law_library", SCRIPT)
ingest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ingest)

API = "/api/content/hmrc-internal-manuals/vat-input-tax"


def section(sid, children=(), body="<p>text</p>"):
    return {
        "base_path": f"/hmrc-internal-manuals/vat-input-tax/{sid.lower()}",
        "title": sid,
        "details": {
            "section_id": sid,
            "body": body,
            "child_section_groups": [
                {
                    "title": "",
                    "child_sections": [
                        {
                            "base_path": f"/hmrc-internal-manuals/vat-input-tax/{c.lower()}",
                            "section_id": c,
                        }
                        for c in children
                    ],
                }
            ],
        },
    }


def fake_api(pages, fail=()):
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path in fail:
            return httpx.Response(404)
        if req.url.path == API:
            return httpx.Response(200, json=pages["root"])
        sid = req.url.path.rsplit("/", 1)[1].upper()
        return httpx.Response(200, json=pages[sid])

    return handler, calls


async def crawl(handler):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = ingest.Fetcher(client, rate_per_host=1000)
        return await ingest.crawl_manual(fetcher, "vat-input-tax")


@pytest.mark.asyncio
async def test_crawl_follows_child_sections_to_every_level_once():
    root = section("ROOT", children=["VIT10000"])
    root["details"].pop("body")
    pages = {
        "root": root,
        "VIT10000": section("VIT10000", children=["VIT10100", "VIT10200"], body=""),
        "VIT10100": section("VIT10100", children=["VIT10110"]),
        "VIT10110": section(
            "VIT10110", children=["VIT10100"]
        ),  # loop back: fetched once
        "VIT10200": section("VIT10200"),
    }
    handler, calls = fake_api(pages)
    result = await crawl(handler)
    got = sorted(p["details"]["section_id"] for p in result["pages"])
    assert got == ["VIT10000", "VIT10100", "VIT10110", "VIT10200"]
    assert len(calls) == len(set(calls)) == 5  # root + 4 pages, none twice


@pytest.mark.asyncio
async def test_crawl_ignores_links_outside_the_manual():
    root = section("ROOT", children=["VIT10000"])
    root["details"]["child_section_groups"][0]["child_sections"].append(
        {
            "base_path": "/hmrc-internal-manuals/vat-food/vfood0100",
            "section_id": "VFOOD0100",
        }
    )
    pages = {"root": root, "VIT10000": section("VIT10000")}
    handler, calls = fake_api(pages)
    result = await crawl(handler)
    assert [p["details"]["section_id"] for p in result["pages"]] == ["VIT10000"]
    assert not any("vat-food" in c for c in calls)


@pytest.mark.asyncio
async def test_crawl_fails_loudly_if_any_page_cannot_be_fetched():
    # A partial crawl must never reach the sync step, or the missing pages
    # would be deleted from the library as "gone from the source".
    pages = {
        "root": section("ROOT", children=["VIT10000", "VIT10100"]),
        "VIT10000": section("VIT10000"),
        "VIT10100": section("VIT10100"),
    }
    handler, _ = fake_api(pages, fail={f"{API}/vit10100"})
    with pytest.raises(RuntimeError, match="1 page"):
        await crawl(handler)
