"""
Law retrieval: legislation gets slots of its own next to the HMRC guidance,
and with "both" the law and the documents each keep their own share.

Regression: with "Both", "Are chocolate-covered biscuits zero-rated?" cited
only HMRC's VFOOD6240 and said the legislation wasn't in its sources. HMRC
guidance filled every law slot (no legislation in the top 40 law results),
although VAT Act 1994, Sch. 8, Group 1, excepted item 2 is in the library and
is the top legislation result for the question.
"""

import uuid

import pytest

from app.agents import retrieval_agent as ra

QUESTION = "Are chocolate-covered biscuits zero-rated?"
EXCEPTED_ITEM_2 = "VAT Act 1994, Sch. 8, Group 1, excepted item 2"


def law(cid, reference, publisher, text="text"):
    return {
        "chunk_id": cid,
        "source": "law",
        "content": text,
        "payload": {"reference": reference, "source": publisher, "text": text},
        "score": 0.5,
    }


GUIDANCE = [
    law(f"g{i}", f"HMRC VAT Food manual, VFOOD62{i}0", "gov.uk",
        "Excepted item 2 excludes biscuits covered with chocolate")
    for i in range(1, 10)
]
LEGISLATION = [
    law("leg-ex2", EXCEPTED_ITEM_2, "legislation.gov.uk",
        "Confectionery, not including cakes or biscuits other than biscuits "
        "wholly or partly covered with chocolate"),
    law("leg-note5", "VAT Act 1994, Sch. 8, Group 1, Note 5", "legislation.gov.uk",
        "Items 2 and 3 of the items overriding the exceptions"),
    law("leg-s30", "VAT Act 1994, s.30(10)", "legislation.gov.uk",
        "Where the supply of any goods has been zero-rated"),
]
DOCS = [
    {"chunk_id": f"d{i}", "document_id": "doc-1",
     "content": f"VAT guide passage {i} about records", "score": 0.4}
    for i in range(1, 10)
]


@pytest.fixture
def searches(monkeypatch):
    calls = {"law": [], "legislation": [], "docs": []}

    async def embed(text):
        return [0.0]

    async def search_law(query_vector, top_k, legislation_only=False):
        if legislation_only:
            calls["legislation"].append(top_k)
            return [dict(c) for c in LEGISLATION[:top_k]]
        calls["law"].append(top_k)
        return [dict(c) for c in GUIDANCE[:top_k]]

    async def search_chunks(**kwargs):
        calls["docs"].append(kwargs)
        return [dict(c) for c in DOCS[: kwargs["top_k"]]]

    monkeypatch.setattr(ra, "embed_single", embed)
    monkeypatch.setattr(ra, "search_law", search_law)
    monkeypatch.setattr(ra, "search_chunks", search_chunks)
    return calls


async def search(sources, top_k=3):
    return await ra.search_sources(
        query=QUESTION,
        sources=sources,
        user_id=str(uuid.uuid4()),
        organisation_id=None,
        top_k=top_k,
        document_ids=["doc-1"],
    )


def refs(results):
    return [r["payload"]["reference"] for r in results if r.get("source") == "law"]


# --------------------------------------------------------------------------- #
# add_legislation (pure)
# --------------------------------------------------------------------------- #


def test_add_legislation_appends_the_best_pieces_not_already_present():
    out = ra.add_legislation(GUIDANCE[:3], LEGISLATION, slots=2)
    assert [c["chunk_id"] for c in out] == ["g1", "g2", "g3", "leg-ex2", "leg-note5"]


def test_add_legislation_skips_duplicates_and_keeps_the_guidance():
    law_list = GUIDANCE[:2] + [LEGISLATION[0]]
    out = ra.add_legislation(law_list, LEGISLATION, slots=2)
    assert [c["chunk_id"] for c in out] == ["g1", "g2", "leg-ex2", "leg-note5", "leg-s30"]


def test_add_legislation_with_none_found_changes_nothing():
    assert ra.add_legislation(GUIDANCE[:3], [], slots=2) == GUIDANCE[:3]


# --------------------------------------------------------------------------- #
# search_sources
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_law_search_brings_the_act_alongside_the_guidance(searches):
    results = await search("law")
    found = refs(results)
    assert EXCEPTED_ITEM_2 in found
    assert any(r.startswith("HMRC VAT Food manual") for r in found)
    assert searches["legislation"] == [ra.LEGISLATION_POOL]
    assert len(results) == 3 + ra.LEGISLATION_SLOTS


@pytest.mark.asyncio
async def test_both_gives_law_and_documents_their_own_share(searches):
    top_k = 3
    results = await search("both", top_k=top_k)

    law_results = [r for r in results if r.get("source") == "law"]
    doc_results = [r for r in results if r.get("source") == "documents"]
    # Nothing cut: law keeps top_k plus its legislation slots, documents top_k.
    assert len(law_results) == top_k + ra.LEGISLATION_SLOTS
    assert len(doc_results) == top_k
    assert EXCEPTED_ITEM_2 in refs(results)
    # Documents are still narrowed to the selected ones; law is not.
    assert searches["docs"][0]["document_ids"] == ["doc-1"]


@pytest.mark.asyncio
async def test_documents_only_never_searches_the_law(searches):
    results = await search("documents")
    assert searches["law"] == [] and searches["legislation"] == []
    assert all(r["source"] == "documents" for r in results)


@pytest.mark.asyncio
async def test_retrieve_end_to_end_keeps_the_act_for_both(searches, monkeypatch):
    """Through retrieve() (simple path), as process_query calls it."""

    async def not_complex(question, query_type):
        return False

    monkeypatch.setattr(ra, "assess_complexity", not_complex)
    from app.services.query_classifier import QueryType

    chunks, trajectory, ok = await ra.retrieve(
        question=QUESTION,
        query_type=QueryType.EXACT,
        user_id=str(uuid.uuid4()),
        organisation_id=None,
        top_k=3,
        document_ids=["doc-1"],
        sources="both",
    )
    assert ok
    assert EXCEPTED_ITEM_2 in refs(chunks)
    assert any(c.get("source") == "documents" for c in chunks)
