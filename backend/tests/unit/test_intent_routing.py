"""
Routing by intent and source choice, and law-backed summaries/briefings.

The classifier itself is a model call (checked by the labelled evaluation set
in tests/eval, run with scripts/eval_intent_routing.py); here its output is
given, and the routing rule and what each route does with the source choice
are tested.
"""

import uuid

import pytest

from app.agents import orchestrator_agent as orch
from app.agents import output_generation_agent as outgen
from app.services.answer_sources import DECLINE_SENTENCE

C = orch.Classification


# --------------------------------------------------------------------------- #
# Parsing the classifier's reply
# --------------------------------------------------------------------------- #


def test_parse_classification_reads_all_fields():
    c = orch.parse_classification(
        "<intent>risk_analysis</intent>\n<confidence>High</confidence>\n"
        "<refers_to_documents>yes</refers_to_documents>\n<reason>r</reason>"
    )
    assert c == C("risk_analysis", "high", True, "r")


@pytest.mark.parametrize(
    "raw",
    ["", "no tags at all", "<intent>make_coffee</intent><confidence>high</confidence>"],
)
def test_parse_classification_unparseable_or_unknown_label_is_unknown(raw):
    c = orch.parse_classification(raw)
    assert c.intent == "unknown"
    assert orch.choose_route(c, "both").route == "query"


# --------------------------------------------------------------------------- #
# The routing rule
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "classification, sources, expected",
    [
        # Query is the default.
        (C("query", "high"), "both", "query"),
        (C("unknown", "high"), "both", "query"),
        (C("query", "low"), "law", "query"),
        # Anything else needs a confident match.
        (C("risk_analysis", "medium", True), "documents", "query"),
        (C("generate_output", "medium"), "law", "query"),
        (C("risk_analysis", "high", True), "documents", "risk_analysis"),
        # "law": only a query or a summary/briefing.
        (C("generate_output", "high"), "law", "generate_output"),
        (C("risk_analysis", "high", True), "law", "query"),
        (C("compare_versions", "high", True), "law", "query"),
        (C("send_email", "high"), "law", "query"),
        # "both": a document workflow only when the request refers to documents.
        (C("risk_analysis", "high", False), "both", "query"),
        (C("compare_versions", "high", False), "both", "query"),
        (C("extract_clauses", "high", False), "both", "query"),
        (C("aggregate_data", "high", False), "both", "query"),
        (C("generate_references", "high", False), "both", "query"),
        (C("risk_analysis", "high", True), "both", "risk_analysis"),
        (C("compare_versions", "high", True), "both", "compare_versions"),
        # A summary over "both" uses law and documents, so needs no reference.
        (C("generate_output", "high", False), "both", "generate_output"),
        # "documents": every workflow, no explicit reference needed.
        (C("extract_clauses", "high", False), "documents", "extract_clauses"),
        (C("send_email", "high"), "both", "send_email"),
    ],
)
def test_choose_route(classification, sources, expected):
    assert orch.choose_route(classification, sources).route == expected


@pytest.mark.asyncio
async def test_classifier_prompt_carries_the_source_choice(monkeypatch):
    sent = {}

    class FakeMessages:
        async def create(self, **kwargs):
            sent["prompt"] = kwargs["messages"][0]["content"]

            class R:
                content = [type("T", (), {"text": "<intent>query</intent>"})()]

            return R()

    class FakeClient:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    monkeypatch.setattr(orch.anthropic, "AsyncAnthropic", FakeClient)
    await orch.classify_intent("Summarise the VAT rules for biscuits", "both")
    assert "<source_choice>Both</source_choice>" in sent["prompt"]
    assert "clearly refers to the user's own uploaded documents" in sent["prompt"]


# --------------------------------------------------------------------------- #
# orchestrate: summaries/briefings get the source choice
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("sources", ["law", "both"])
async def test_summary_is_routed_to_output_with_the_source_choice(
    monkeypatch, sources
):
    calls = []

    async def no_send(**kwargs):
        return None

    async def classify(request, sources="documents"):
        return C("generate_output", "high")

    async def fake_generate_output(**kwargs):
        calls.append(kwargs)
        return {"output_id": "x"}

    monkeypatch.setattr(orch.manager, "send_to_user", no_send)
    monkeypatch.setattr(orch, "classify_intent", classify)
    monkeypatch.setattr(outgen, "generate_output", fake_generate_output)

    result = await orch.orchestrate(
        request="Summarise the VAT rules for biscuits",
        user_id=str(uuid.uuid4()),
        conversation_id=str(uuid.uuid4()),
        organisation_id=None,
        tier="pro",
        document_ids=["doc-1"],
        db=None,
        sources=sources,
        has_documents=True,
    )
    assert result["intent"] == "generate_output"
    assert calls[0]["sources"] == sources
    assert calls[0]["document_ids"] == ["doc-1"]


# --------------------------------------------------------------------------- #
# Law-backed summaries/briefings
# --------------------------------------------------------------------------- #

LAW_RESULT = {
    "chunk_id": "law-1",
    "source": "law",
    "content": "Biscuits wholly or partly covered with chocolate are standard-rated.",
    "payload": {
        "reference": "VAT Act 1994, Sch. 8, Group 1, excepted item 2",
        "source": "legislation.gov.uk",
        "title": "Value Added Tax Act 1994",
        "url": "https://www.legislation.gov.uk/ukpga/1994/23/schedule/8",
        "link_status": "ok",
    },
    "score": 0.9,
}
DOC_RESULT = {
    "chunk_id": "doc-chunk-1",
    "source": "documents",
    "document_id": "doc-1",
    "content": "Our supplier sells chocolate digestives.",
    "score": 0.5,
}


@pytest.fixture
def briefing(monkeypatch):
    """Stub retrieval, the model, storage and the socket for generate_output."""
    seen = {"retrieve": [], "prompts": [], "stored": [], "events": []}

    def set_results(results, model_text):
        async def retrieve(**kwargs):
            seen["retrieve"].append(kwargs)
            return [dict(r) for r in results], [], bool(results)

        async def fake_format_output(output_type, source_material, filled_prompt=None):
            seen["prompts"].append(filled_prompt)
            return model_text

        from app.agents import retrieval_agent

        monkeypatch.setattr(retrieval_agent, "retrieve", retrieve)
        monkeypatch.setattr(outgen, "format_output", fake_format_output)

    async def detect(request):
        seen["detected"] = True
        return "due_diligence_summary"

    async def store_output(**kwargs):
        seen["stored"].append(kwargs)
        return {
            "output_id": "out-1",
            "output_type": kwargs["output_type"],
            "output_type_label": outgen.OUTPUT_TYPES[kwargs["output_type"]],
            "is_permanent": True,
            "expires_at": None,
        }

    async def send(**kwargs):
        seen["events"].append(kwargs["message"])

    def enrich(chunks, db):
        for c in chunks:
            c.update(filename="supplier.pdf", page_number=2, chunk_index=0)
        return chunks

    monkeypatch.setattr(outgen, "detect_output_type_with_fallback", detect)
    monkeypatch.setattr(outgen, "store_output", store_output)
    monkeypatch.setattr(outgen, "save_exchange", lambda **kw: None)
    monkeypatch.setattr(outgen.manager, "send_to_user", send)
    monkeypatch.setattr(outgen, "enrich_chunks", enrich)
    seen["set_results"] = set_results
    return seen


async def make(sources, document_ids=None):
    return await outgen.generate_output(
        request="Summarise the VAT rules for biscuits",
        user_id=str(uuid.uuid4()),
        organisation_id=None,
        document_ids=document_ids or [],
        db=None,
        tier="professional",
        conversation_id=str(uuid.uuid4()),
        sources=sources,
        has_documents=True,
    )


@pytest.mark.asyncio
async def test_law_briefing_searches_law_and_cites_by_reference(briefing):
    briefing["set_results"](
        [LAW_RESULT],
        "Executive Summary: Chocolate-covered biscuits are standard-rated [L1]. "
        "Made up [L7].",
    )
    info = await make("law")

    assert briefing["retrieve"][0]["sources"] == "law"
    # From law alone, always a briefing; no document report types.
    assert info["output_type"] == "executive_briefing"
    assert "detected" not in briefing
    # The model was given numbered law sources.
    assert '<source id="L1" type="law" kind="legislation">' in briefing["prompts"][0]
    # Stored and sent with checked referenced citations; [L7] removed.
    stored = briefing["stored"][0]
    assert "[L1]" in stored["formatted_content"]
    assert "[L7]" not in stored["formatted_content"]
    (cit,) = stored["citations"]
    assert cit["id"] == "L1" and cit["source"] == "law"
    assert cit["reference"] == LAW_RESULT["payload"]["reference"]
    event = briefing["events"][-1]
    assert event["event"] == "output_ready"
    assert event["citations"] == stored["citations"]


@pytest.mark.asyncio
async def test_both_briefing_uses_law_and_the_selected_documents(briefing):
    briefing["set_results"](
        [LAW_RESULT, DOC_RESULT],
        "Executive Summary: Standard-rated [L1]. The supplier sells them [D1].",
    )
    await make("both", document_ids=["doc-1"])

    call = briefing["retrieve"][0]
    assert call["sources"] == "both" and call["document_ids"] == ["doc-1"]
    prompt = briefing["prompts"][0]
    assert '<source id="L1" type="law" kind="legislation">' in prompt
    assert '<source id="D1" type="user_document" kind="user_document">' in prompt
    assert "<filename>supplier.pdf</filename>" in prompt
    ids = [c["id"] for c in briefing["stored"][0]["citations"]]
    assert ids == ["L1", "D1"]


@pytest.mark.asyncio
async def test_briefing_with_no_sources_declines_without_the_model(briefing):
    briefing["set_results"]([], "should not be used")
    await make("law")
    assert briefing["prompts"] == []
    assert briefing["stored"][0]["formatted_content"].startswith(DECLINE_SENTENCE)
    assert briefing["stored"][0]["citations"] == []


@pytest.mark.asyncio
async def test_documents_only_output_keeps_the_document_path(briefing):
    briefing["set_results"]([DOC_RESULT], "Summary [Document: supplier.pdf, Page: 2, Chunk: 0]")
    await make("documents", document_ids=["doc-1"])
    # Unchanged: the classic prompt (no numbered sources), output type detected.
    assert briefing["prompts"] == [None]
    assert briefing["detected"] is True
    assert briefing["retrieve"][0].get("sources", "documents") == "documents"
