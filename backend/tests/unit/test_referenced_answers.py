"""Source choice, merging split law pieces, RRF, and citation checking."""

import pytest

from app.services.answer_sources import (
    DECLINE_SENTENCE,
    NO_DOCUMENTS_NOTE,
    SOURCE_BOTH,
    SOURCE_DOCUMENTS,
    SOURCE_LAW,
    decline_hint,
    decline_message,
    is_decline,
    resolve_sources,
    searches_documents,
    searches_law,
)
from app.services.law_parsing import format_citation
from app.services.referenced_answers import (
    assign_ids,
    build_sources_xml,
    check_citations,
    merge_law_parts,
    strip_citation_marks,
)
from app.services.rrf_service import reciprocal_rank_fusion, rrf_merge

# --------------------------------------------------------------------------- #
# Helpers: results shaped like search_law / search_chunks output
# --------------------------------------------------------------------------- #


def law(cid, reference, text, part=0, link_status="ok", url=None):
    return {
        "chunk_id": cid,
        "source": SOURCE_LAW,
        "content": text,
        "payload": {
            "source": "legislation.gov.uk",
            "title": "Value Added Tax Act 1994",
            "reference": reference,
            "url": url or f"https://www.legislation.gov.uk/x/{cid}",
            "heading": "Zero-rating",
            "text": text,
            "part": part,
            "link_status": link_status,
            "last_updated": "2026-08-04",
        },
    }


def doc(cid, text, filename="lease.pdf", page=2, chunk_index=0):
    return {
        "chunk_id": cid,
        "source": SOURCE_DOCUMENTS,
        "content": text,
        "document_id": "doc-1",
        "filename": filename,
        "page_number": page,
        "chunk_index": chunk_index,
    }


# --------------------------------------------------------------------------- #
# Source choice
# --------------------------------------------------------------------------- #


def test_default_is_both_when_user_has_documents():
    assert resolve_sources(None, None, has_documents=True).sources == SOURCE_BOTH


def test_default_is_law_when_user_has_no_documents():
    choice = resolve_sources(None, None, has_documents=False)
    assert choice.sources == SOURCE_LAW
    assert choice.note is None  # nothing was asked for, so nothing to explain


@pytest.mark.parametrize("requested", [SOURCE_DOCUMENTS, SOURCE_BOTH])
def test_document_choices_fall_back_to_law_without_documents(requested):
    # Never an error: the question is answered from law, with a note why.
    choice = resolve_sources(requested, None, has_documents=False)
    assert choice.sources == SOURCE_LAW
    assert choice.note == NO_DOCUMENTS_NOTE
    assert "Upload documents to search them too" in choice.note


def test_saved_conversation_choice_is_used_for_follow_ups():
    assert resolve_sources(None, SOURCE_LAW, has_documents=True).sources == SOURCE_LAW
    assert (
        resolve_sources(None, SOURCE_DOCUMENTS, has_documents=True).sources
        == SOURCE_DOCUMENTS
    )


def test_explicit_choice_overrides_saved_choice():
    assert (
        resolve_sources(SOURCE_DOCUMENTS, SOURCE_LAW, has_documents=True).sources
        == SOURCE_DOCUMENTS
    )


def test_unknown_source_is_rejected():
    with pytest.raises(ValueError):
        resolve_sources("web", None, has_documents=True)


def test_which_collections_each_choice_searches():
    assert (searches_law(SOURCE_LAW), searches_documents(SOURCE_LAW)) == (True, False)
    assert (searches_law(SOURCE_DOCUMENTS), searches_documents(SOURCE_DOCUMENTS)) == (
        False,
        True,
    )
    assert (searches_law(SOURCE_BOTH), searches_documents(SOURCE_BOTH)) == (True, True)


def test_decline_suggests_the_other_source_options():
    msg = decline_message(SOURCE_LAW, has_documents=True)
    assert msg.startswith(DECLINE_SENTENCE)
    assert "'My documents' or 'Both'" in msg
    assert "'UK tax law' or 'Both'" in decline_hint(SOURCE_DOCUMENTS, True)
    assert "'UK tax law' or 'My documents'" in decline_hint(SOURCE_BOTH, True)


def test_decline_without_documents_suggests_uploading():
    msg = decline_message(SOURCE_LAW, has_documents=False)
    assert msg == f"{DECLINE_SENTENCE} Upload documents to search them too."
    assert is_decline(msg)
    assert not is_decline("Food is zero-rated [L1].")


# --------------------------------------------------------------------------- #
# RRF over any number of lists
# --------------------------------------------------------------------------- #


def test_rrf_two_lists_unchanged_behaviour():
    a, b, c = ({"chunk_id": x} for x in "abc")
    # b is ranked in both lists, so it wins
    assert [r["chunk_id"] for r in reciprocal_rank_fusion([a, b], [b, c], 3)] == [
        "b",
        "a",
        "c",
    ]


def test_rrf_merges_law_and_document_lists_keeping_labels():
    law_list = [
        law("l1", "VAT Act 1994, s.30", "x"),
        law("l2", "VAT Act 1994, s.1", "y"),
    ]
    doc_list = [doc("d1", "lease"), doc("d2", "more")]
    merged = rrf_merge([law_list, doc_list], top_k=10)
    # Equal ranks interleave: first of each list, then second of each.
    assert [r["chunk_id"] for r in merged] == ["l1", "d1", "l2", "d2"]
    assert [r["source"] for r in merged] == ["law", "documents", "law", "documents"]


# --------------------------------------------------------------------------- #
# Merging split parts of one law paragraph
# --------------------------------------------------------------------------- #


def test_split_parts_with_same_reference_become_one_result():
    ref = "HMRC VAT Food manual, VFOOD4240"
    results = [
        law("p1", ref, "second part", part=1),
        doc("d1", "lease text"),
        law("p0", ref, "first part", part=0),
        law("x", "VAT Act 1994, s.30", "other"),
    ]
    merged = merge_law_parts(results)
    assert [r["chunk_id"] for r in merged] == ["p1", "d1", "x"]  # best rank kept
    assert merged[0]["content"] == "first part\nsecond part"  # in part order
    assert merged[0]["chunk_ids"] == ["p0", "p1"]
    assert merged[2]["content"] == "other"


def test_same_part_retrieved_twice_counts_once():
    ref = "VAT Act 1994, s.30(2)"
    merged = merge_law_parts([law("a", ref, "only part"), law("a", ref, "only part")])
    assert len(merged) == 1 and merged[0]["content"] == "only part"


def test_different_references_are_not_merged():
    merged = merge_law_parts(
        [
            law("a", "VAT Act 1994, s.30(1)", "one"),
            law("b", "VAT Act 1994, s.30(2)", "two"),
        ]
    )
    assert len(merged) == 2


# --------------------------------------------------------------------------- #
# IDs and the sources the model sees
# --------------------------------------------------------------------------- #


def test_ids_are_numbered_per_source_in_rank_order():
    results = assign_ids([law("a", "R1", "t"), doc("d", "t"), law("b", "R2", "t")])
    assert [r["cite_id"] for r in results] == ["L1", "D1", "L2"]


def test_sources_xml_has_id_reference_and_only_ok_links():
    results = assign_ids(
        [
            law(
                "a",
                "VAT Act 1994, s.30",
                "Zero-rating text",
                url="https://ok.example/30",
            ),
            law("b", "VAT Act 1994, s.31", "Exempt text", link_status="broken"),
            doc("d", "The tenant must give notice & pay."),
        ]
    )
    xml = build_sources_xml(results)
    assert '<source id="L1" type="law" kind="legislation">' in xml
    assert "<reference>VAT Act 1994, s.30</reference>" in xml
    assert "<url>https://ok.example/30</url>" in xml
    assert "x/b" not in xml  # the broken link is never given to the model
    assert '<source id="D1" type="user_document" kind="user_document">' in xml
    assert "<filename>lease.pdf</filename>" in xml
    assert "notice &amp; pay" in xml  # source text is escaped


# --------------------------------------------------------------------------- #
# Citation checking
# --------------------------------------------------------------------------- #


@pytest.fixture
def given():
    return assign_ids(
        [
            law("a", "VAT Act 1994, s.30", "zero-rating", url="https://ok.example/30"),
            law("b", "VAT Act 1994, s.31", "exemption", link_status="broken"),
            doc("d", "lease text"),
        ]
    )


def test_valid_citations_are_kept_in_order_of_first_use(given):
    answer, citations, invalid = check_citations(
        "Exempt supplies [L2]. Zero-rated [L1]. The lease says so [D1][L1].", given
    )
    assert (
        answer == "Exempt supplies [L2]. Zero-rated [L1]. The lease says so [D1][L1]."
    )
    assert [c["id"] for c in citations] == ["L2", "L1", "D1"]
    assert invalid == []


def test_unknown_ids_are_removed_and_reported(given):
    answer, citations, invalid = check_citations(
        "Zero-rated [L1]. Made up [L7]. Also [D4].", given
    )
    assert answer == "Zero-rated [L1]. Made up. Also."
    assert [c["id"] for c in citations] == ["L1"]
    assert invalid == ["[L7]", "[D4]"]


def test_grouped_citations_are_split_and_checked(given):
    answer, citations, invalid = check_citations("Both apply [L1, L9, D1].", given)
    assert answer == "Both apply [L1][D1]."
    assert [c["id"] for c in citations] == ["L1", "D1"]
    assert invalid == ["[L9]"]


def test_other_citation_forms_are_removed(given):
    answer, _, invalid = check_citations(
        "A claim [Document: lease.pdf, Page: 2, Chunk: 0]. Another [S3].", given
    )
    assert answer == "A claim. Another."
    assert invalid == ["[Document: lease.pdf, Page: 2, Chunk: 0]", "[S3]"]


def test_law_citation_uses_format_citation_and_hides_broken_links(given):
    _, citations, _ = check_citations("Zero-rated [L1]. Exempt [L2].", given)
    ok, broken = citations
    assert ok["reference"] == "VAT Act 1994, s.30"
    assert ok["url"] == "https://ok.example/30"
    assert ok["display"] == "[VAT Act 1994, s.30](https://ok.example/30)"
    # link_status "broken": the reference is shown, never the link
    assert broken["url"] is None
    assert broken["display"] == "VAT Act 1994, s.31"
    assert broken["link_status"] == "broken"


def test_document_citation_keeps_its_fields(given):
    _, citations, _ = check_citations("The lease says so [D1].", given)
    (c,) = citations
    assert c == {
        "id": "D1",
        "source": "documents",
        "kind": "user_document",
        "filename": "lease.pdf",
        "page_number": 2,
        "chunk_index": 0,
        "document_id": "doc-1",
        "text": "lease text",
    }


@pytest.mark.parametrize(
    "status,linked",
    [("ok", True), ("broken", False), ("redirected", False), (None, False)],
)
def test_format_citation_links_only_ok(status, linked):
    payload = {
        "reference": "VAT Act 1994, s.30",
        "url": "https://x/30",
        "link_status": status,
    }
    out = format_citation(payload)
    assert out == (
        "[VAT Act 1994, s.30](https://x/30)" if linked else "VAT Act 1994, s.30"
    )


def test_history_marks_are_stripped_before_replay():
    assert (
        strip_citation_marks("Zero-rated [L1]. Lease [D1][L2].") == "Zero-rated. Lease."
    )


# --------------------------------------------------------------------------- #
# Prompt caching guard
# --------------------------------------------------------------------------- #


def test_cached_system_prompt_is_long_enough_and_fixed():
    from app.services.claude_service import REFERENCED_SYSTEM_PROMPT

    # Claude Haiku 5.5 caches prefixes of 512+ tokens. Measured: 3,796 chars =
    # 1,424 tokens (~2.7 chars/token), so 2,500 chars is roughly 940 tokens:
    # a clear margin above the minimum if the prompt is ever shortened.
    assert len(REFERENCED_SYSTEM_PROMPT) > 2500
    # Anything that varies per request would break the cache.
    for volatile in ("{question}", "{context}", "{date}"):
        assert volatile not in REFERENCED_SYSTEM_PROMPT
    assert DECLINE_SENTENCE in REFERENCED_SYSTEM_PROMPT


def test_repeated_document_passages_are_kept_once():
    from app.services.referenced_answers import dedupe_documents

    results = [
        doc("d1", "You must keep a record of all taxable supplies."),
        law("a", "VAT Act 1994, s.30", "x"),
        doc("d2", "You must keep a record of  all taxable supplies.\n"),  # same text
        doc("d3", "A different passage."),
    ]
    assert [r["chunk_id"] for r in dedupe_documents(results)] == ["d1", "a", "d3"]


def test_same_text_in_different_documents_is_kept():
    from app.services.referenced_answers import dedupe_documents

    a, b = doc("d1", "Same clause."), doc("d2", "Same clause.")
    b["document_id"] = "doc-2"
    assert len(dedupe_documents([a, b])) == 2
