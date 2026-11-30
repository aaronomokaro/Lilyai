"""
"Both" must search the law library plus the selected documents, whatever the
intent classifier says about the question.

Regression: a general tax question ("Are chocolate-covered biscuits
zero-rated?") with "Both" selected and a document toggled on in the context
panel was classified "unknown", and the unknown-intent branch called the query
workflow without the source choice, so it fell back to documents-only and
declined with the documents-only hint.
"""

import uuid

import pytest

from app.agents import orchestrator_agent, retrieval_agent
from app.services import query_service

QUESTION = "Are chocolate-covered biscuits zero-rated?"
VAT_GUIDE_ID = str(uuid.uuid4())


@pytest.fixture
def captured_query(monkeypatch):
    """Stub out the network: record what process_query is asked to do."""
    calls = []

    async def no_send(**kwargs):
        return None

    async def fake_process_query(**kwargs):
        calls.append(kwargs)
        kwargs["result"].update(answer="ok")
        yield "ok"

    monkeypatch.setattr(orchestrator_agent.manager, "send_to_user", no_send)
    monkeypatch.setattr(query_service, "process_query", fake_process_query)
    return calls


def set_intent(monkeypatch, intent, confidence="high", refers=False):
    async def classify(request, sources="documents"):
        return orchestrator_agent.Classification(intent, confidence, refers)

    monkeypatch.setattr(orchestrator_agent, "classify_intent", classify)


async def ask(sources):
    return await orchestrator_agent.orchestrate(
        request=QUESTION,
        user_id=str(uuid.uuid4()),
        conversation_id=str(uuid.uuid4()),
        organisation_id=None,
        tier="pro",
        document_ids=[VAT_GUIDE_ID],
        db=None,
        sources=sources,
        has_documents=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["unknown", "query", "something_new"])
async def test_both_with_selected_document_keeps_both(
    monkeypatch, captured_query, intent
):
    set_intent(monkeypatch, intent)
    result = await ask("both")

    assert result["intent"] == "query"
    (call,) = captured_query
    assert call["sources"] == "both"
    assert call["document_ids"] == [VAT_GUIDE_ID]
    assert call["has_documents"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("sources", ["law", "documents", "both"])
async def test_unknown_intent_keeps_every_source_choice(
    monkeypatch, captured_query, sources
):
    set_intent(monkeypatch, "unknown")
    await ask(sources)
    assert captured_query[0]["sources"] == sources


@pytest.mark.asyncio
async def test_both_retrieval_searches_law_and_only_the_selected_documents(
    monkeypatch,
):
    """For "both", law is always searched, unfiltered, alongside the
    selected documents; document_ids narrow only the document search."""
    law_calls, doc_calls = [], []

    async def embed(text):
        return [0.0]

    async def search_law(query_vector, top_k, legislation_only=False):
        if not legislation_only:
            law_calls.append(top_k)
        return [
            {
                "chunk_id": "law-1",
                "source": "law",
                "content": "Biscuits wholly or partly covered with chocolate",
                "payload": {},
                "score": 0.9,
            }
        ]

    async def search_chunks(**kwargs):
        doc_calls.append(kwargs)
        return [
            {
                "chunk_id": "doc-1",
                "document_id": VAT_GUIDE_ID,
                "content": "VAT records must be kept for six years",
                "score": 0.5,
            }
        ]

    monkeypatch.setattr(retrieval_agent, "embed_single", embed)
    monkeypatch.setattr(retrieval_agent, "search_law", search_law)
    monkeypatch.setattr(retrieval_agent, "search_chunks", search_chunks)

    chunks = await retrieval_agent.search_sources(
        query=QUESTION,
        sources="both",
        user_id=str(uuid.uuid4()),
        organisation_id=None,
        top_k=5,
        document_ids=[VAT_GUIDE_ID],
    )

    assert len(law_calls) == 1
    assert len(doc_calls) == 1 and doc_calls[0]["document_ids"] == [VAT_GUIDE_ID]
    assert {c["source"] for c in chunks} == {"law", "documents"}


def test_query_workflow_requires_a_source_choice():
    """No silent "documents" default left to fall back on."""
    import inspect

    params = inspect.signature(orchestrator_agent._run_query_workflow).parameters
    assert params["sources"].default is inspect.Parameter.empty
    assert params["has_documents"].default is inspect.Parameter.empty
