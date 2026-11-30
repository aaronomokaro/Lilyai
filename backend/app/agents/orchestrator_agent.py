import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

import anthropic

from app.core.config import get_settings
from app.services.websocket_service import manager

settings = get_settings()
logger = logging.getLogger(__name__)

# What each source choice is called in the selector (and in the prompt).
_SOURCE_LABELS = {"law": "UK tax law", "documents": "My documents", "both": "Both"}

_SOURCE_GUIDANCE = {
    "law": (
        "The user chose UK tax law only. Their documents are not available, so "
        "choose only query, generate_output or unknown."
    ),
    "documents": (
        "The user chose their own documents only, so requests are about their "
        "uploaded documents."
    ),
    "both": (
        "The user chose both the law library and their documents. Choose a "
        "document category (risk_analysis, extract_clauses, compare_versions, "
        "aggregate_data, generate_references) only when the request clearly "
        "refers to the user's own uploaded documents. A question about UK tax "
        "law is a query even if it mentions risks, penalties or a comparison."
    ),
}

INTENT_CLASSIFICATION_PROMPT = """You are routing a request in LilyAI, a research assistant for UK tax, legal and finance professionals. LilyAI answers from two kinds of source: an official UK tax law library (legislation and HMRC guidance) and documents the user has uploaded.

<source_choice>{source_label}</source_choice>
<source_guidance>{source_guidance}</source_guidance>

<request>{request}</request>

<categories>
<category id="query">Any factual question, about UK tax law or about the user's documents. Most requests are queries. Examples: "Are chocolate-covered biscuits zero-rated?", "What is the VAT registration threshold?", "Is there a penalty if I file my VAT return late?", "What are the risks of registering for VAT late?", "Compare the VAT treatment of cakes and biscuits", "What is the notice period in this contract?"</category>
<category id="generate_output">User wants a written summary, briefing, overview or report produced, on a tax topic or on their documents. Examples: "Summarise the VAT rules for biscuits", "Write a briefing on reclaiming VAT on entertainment", "Summarise my uploaded VAT guide".</category>
<category id="risk_analysis">User wants risks, issues or red flags identified in their own documents. Examples: "What risks are in this agreement?", "Flag any concerns in my contract." A question about what the risks or penalties are under tax law is a query.</category>
<category id="extract_clauses">User wants specific clauses, fields or sections extracted from their documents. Examples: "Pull out all the payment terms", "List the termination clauses." A question about what one term says ("What is the notice period in this contract?") is a query.</category>
<category id="compare_versions">User wants two versions of one of their documents compared. Example: "What changed between version 1 and version 2 of my lease?" Comparing two tax rules or treatments is a query.</category>
<category id="aggregate_data">User wants data points pulled together across several of their documents. Example: "What are the total contract values across all these agreements?"</category>
<category id="generate_references">User wants a reference list or bibliography of their documents.</category>
<category id="send_email">User wants to send content by email. Example: "Email this summary to my client."</category>
<category id="save_to_drive">User wants to save content to Google Drive.</category>
<category id="unknown">The message is not a request or question at all, such as a greeting, thanks or gibberish.</category>
</categories>

<rules>
<rule id="1">Classify into exactly one category.</rule>
<rule id="2">If you are unsure between query and any other category, choose query.</rule>
<rule id="3">refers_to_documents is yes only when the request clearly refers to the user's own uploaded documents (for example "this contract", "my documents", "the uploaded guide", "these agreements"). A general tax topic is no.</rule>
<rule id="4">confidence is high only when the request clearly and unambiguously asks for that category.</rule>
</rules>

Respond in this exact format:
<intent>category_name</intent>
<confidence>high|medium|low</confidence>
<refers_to_documents>yes|no</refers_to_documents>
<reason>one sentence explaining the classification</reason>"""

# Workflows that only work on the user's documents.
DOCUMENT_WORKFLOWS = frozenset(
    {
        "risk_analysis",
        "extract_clauses",
        "compare_versions",
        "aggregate_data",
        "generate_references",
    }
)
CONFIRMATION_INTENTS = frozenset({"send_email", "save_to_drive"})
KNOWN_INTENTS = (
    DOCUMENT_WORKFLOWS | CONFIRMATION_INTENTS | {"query", "generate_output", "unknown"}
)
# A workflow other than a query needs a confident, positive match.
CONFIDENT = frozenset({"high"})


@dataclass(frozen=True)
class Classification:
    intent: str
    confidence: str = "low"
    refers_to_documents: bool = False
    reason: str = ""


@dataclass(frozen=True)
class Route:
    route: str  # the workflow to run
    classification: Classification
    why: str


def parse_classification(raw_text: str) -> Classification:
    def tag(name, default):
        m = re.search(rf"<{name}>(.*?)</{name}>", raw_text, re.S)
        return m.group(1).strip().lower() if m else default

    intent = tag("intent", "unknown")
    return Classification(
        intent=intent if intent in KNOWN_INTENTS else "unknown",
        confidence=tag("confidence", "low"),
        refers_to_documents=tag("refers_to_documents", "no") == "yes",
        reason=tag("reason", ""),
    )


def choose_route(c: Classification, sources: str) -> Route:
    """
    Pure routing rule. A query is the default; anything else needs a
    confident, positive match that the source choice allows:
      - "law": a query or a summary/briefing only (no documents to work on);
      - "both": a document workflow only when the request refers to the
        user's documents;
      - "documents": every workflow.
    """
    intent = c.intent
    if intent in ("query", "unknown"):
        return Route("query", c, "a question" if intent == "query" else "not a request")
    if c.confidence not in CONFIDENT:
        return Route("query", c, f"not confident ({c.confidence}) about {intent}")
    if intent == "generate_output":
        return Route("generate_output", c, "summary or briefing")
    if sources == "law":
        return Route("query", c, f"{intent} needs documents; UK tax law chosen")
    if (
        sources == "both"
        and intent in DOCUMENT_WORKFLOWS
        and not c.refers_to_documents
    ):
        return Route("query", c, f"{intent} but the request doesn't refer to documents")
    return Route(intent, c, "confident match")


async def classify_intent(request: str, sources: str = "documents") -> Classification:
    client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    response = await client.messages.create(
        model=settings.MODEL_CLASSIFIER,
        max_tokens=200,
        messages=[
            {
                "role": "user",
                "content": INTENT_CLASSIFICATION_PROMPT.format(
                    request=request,
                    source_label=_SOURCE_LABELS.get(sources, sources),
                    source_guidance=_SOURCE_GUIDANCE.get(sources, ""),
                ),
            }
        ],
    )
    c = parse_classification(response.content[0].text.strip())
    if c.confidence == "low":
        logger.warning(
            f"low confidence intent classification: intent={c.intent}, "
            f"reason={c.reason}, request={request[:100]}"
        )
    return c


async def decide_route(request: str, sources: str) -> Route:
    """Classify the request with the source choice, then apply the routing rule."""
    return choose_route(await classify_intent(request, sources), sources)


async def requires_confirmation(intent: str) -> bool:
    # Irreversible actions require explicit user confirmation
    return intent in ["send_email", "save_to_drive"]


async def orchestrate(
    request: str,
    user_id: str,
    conversation_id: str,
    organisation_id: str,
    tier: str,
    document_ids: list,
    db,
    sources: str = "documents",
    has_documents: bool = True,
) -> dict:
    # A query unless the classifier confidently finds something else that the
    # source choice allows (see choose_route): with "UK tax law" only a query
    # or a summary/briefing; with "Both" a document workflow only when the
    # request refers to the user's documents.
    decision = await decide_route(request, sources)
    intent = decision.route
    logger.info(
        "route=%s sources=%s classified=%s/%s refers_to_documents=%s (%s)",
        intent, sources, decision.classification.intent,
        decision.classification.confidence,
        decision.classification.refers_to_documents, decision.why,
    )

    # Notify frontend of progress
    await manager.send_to_user(
        user_id=user_id,
        message={
            "event": "orchestrator_progress",
            "step": "classified",
            "intent": intent,
        },
    )

    # Confirmation required for irreversible actions
    if await requires_confirmation(intent):
        return {
            "requires_confirmation": True,
            "intent": intent,
            "message": f"This will {intent.replace('_', ' ')}. Please confirm.",
        }

    # Route to the correct workflow or agent
    if intent == "query":
        return await _run_query_workflow(
            request=request,
            user_id=user_id,
            conversation_id=conversation_id,
            organisation_id=organisation_id,
            tier=tier,
            document_ids=document_ids,
            db=db,
            sources=sources,
            has_documents=has_documents,
        )

    elif intent == "risk_analysis":
        return await _run_risk_workflow(
            request=request,
            user_id=user_id,
            conversation_id=conversation_id,
            organisation_id=organisation_id,
            document_ids=document_ids,
            db=db,
        )

    elif intent == "generate_output":
        return await _run_output_workflow(
            request=request,
            user_id=user_id,
            conversation_id=conversation_id,
            organisation_id=organisation_id,
            tier=tier,
            document_ids=document_ids,
            db=db,
            sources=sources,
            has_documents=has_documents,
        )

    elif intent == "extract_clauses":
        return await _run_extraction_workflow(
            request=request,
            user_id=user_id,
            conversation_id=conversation_id,
            organisation_id=organisation_id,
            document_ids=document_ids,
            db=db,
        )

    elif intent == "compare_versions":
        return await _run_comparison_workflow(
            request=request,
            user_id=user_id,
            conversation_id=conversation_id,
            organisation_id=organisation_id,
            document_ids=document_ids,
            db=db,
        )

    elif intent == "aggregate_data":
        return await _run_aggregation_workflow(
            request=request,
            user_id=user_id,
            conversation_id=conversation_id,
            organisation_id=organisation_id,
            document_ids=document_ids,
            db=db,
        )

    elif intent == "generate_references":
        return await _run_reference_workflow(
            request=request,
            user_id=user_id,
            conversation_id=conversation_id,
            organisation_id=organisation_id,
            document_ids=document_ids,
            db=db,
        )

    else:
        # unknown or unhandled intent - treat as a query, over the sources the
        # user chose. (General tax questions land here: the classifier's
        # "query" category is about document content, so it often says
        # "unknown" for them.)
        return await _run_query_workflow(
            request=request,
            user_id=user_id,
            conversation_id=conversation_id,
            organisation_id=organisation_id,
            tier=tier,
            document_ids=document_ids,
            db=db,
            sources=sources,
            has_documents=has_documents,
        )


async def _run_query_workflow(
    request,
    user_id,
    conversation_id,
    organisation_id,
    tier,
    document_ids,
    db,
    *,
    # Required, no default: a missing choice must fail loudly, not silently
    # narrow the search to the user's documents.
    sources,
    has_documents,
):
    from uuid import UUID

    from app.services.query_service import process_query

    await manager.send_to_user(
        user_id=user_id,
        message={"event": "orchestrator_progress", "step": "running_query"},
    )

    answer: dict = {}
    async for _token in process_query(
        question=request,
        conversation_id=UUID(conversation_id),
        user_id=UUID(user_id),
        organisation_id=UUID(organisation_id) if organisation_id else None,
        tier=tier,
        db=db,
        document_ids=document_ids,
        result=answer,
        sources=sources,
        has_documents=has_documents,
    ):
        pass  # tokens are streamed to the client inside process_query

    # query_id, answer and citations: returned in the HTTP response as a
    # fallback for clients that missed the WebSocket stream.
    return {"intent": "query", "status": "completed", "result": answer}


def _finish_workflow(intent, request, conversation_id, result, text, chunks, db):
    """
    The shared ending for the non-streaming workflows (risk analysis,
    extraction, comparison, aggregation, references): build citations from the
    answer text, save the exchange to the conversation, and return the answer
    so the HTTP response can deliver it - the same answer/citations shape the
    query path returns.
    """
    from app.services.conversation_service import build_citations, save_exchange

    if isinstance(result, dict) and result.get("error"):
        text, chunks = result["error"], []

    text = (text or "").strip() or "No result was produced for this request."
    citations = build_citations(text, chunks or [])

    save_exchange(
        db=db,
        conversation_id=conversation_id,
        question=request,
        answer=text,
        intent=intent,
        citations=citations,
    )

    return {
        "intent": intent,
        "status": "completed",
        "result": {"answer": text, "citations": citations},
    }


async def _run_risk_workflow(
    request, user_id, conversation_id, organisation_id, document_ids, db
):
    from app.agents.risk_analysis_agent import analyse_risks
    from app.services.conversation_service import format_risk_findings

    await manager.send_to_user(
        user_id=user_id,
        message={"event": "orchestrator_progress", "step": "running_risk_analysis"},
    )

    result = await analyse_risks(
        request=request,
        user_id=user_id,
        organisation_id=organisation_id,
        document_ids=document_ids,
        db=db,
    )

    # Findings are structured; render them as answer text with citation marks.
    return _finish_workflow(
        "risk_analysis", request, conversation_id, result,
        text=format_risk_findings(result), chunks=result.get("chunks"), db=db,
    )


async def _run_output_workflow(
    request,
    user_id,
    conversation_id,
    organisation_id,
    tier,
    document_ids,
    db,
    *,
    sources,
    has_documents,
):
    from app.agents.output_generation_agent import generate_output

    await manager.send_to_user(
        user_id=user_id,
        message={"event": "orchestrator_progress", "step": "generating_output"},
    )

    # Pass the user's real plan tier - it decides whether the output is
    # permanent or expires (generate_output defaults to "starter" otherwise).
    result = await generate_output(
        request=request,
        user_id=user_id,
        organisation_id=organisation_id,
        document_ids=document_ids,
        db=db,
        tier=tier,
        conversation_id=conversation_id,
        sources=sources,
        has_documents=has_documents,
    )

    return {"intent": "generate_output", "status": "completed", "result": result}


async def _run_extraction_workflow(
    request, user_id, conversation_id, organisation_id, document_ids, db
):
    from app.services.workflows import run_review_extraction

    await manager.send_to_user(
        user_id=user_id,
        message={"event": "orchestrator_progress", "step": "extracting_clauses"},
    )

    result = await run_review_extraction(
        request=request,
        user_id=user_id,
        organisation_id=organisation_id,
        document_ids=document_ids,
        db=db,
    )

    return _finish_workflow(
        "extract_clauses", request, conversation_id, result,
        text=result.get("result"), chunks=result.get("chunks"), db=db,
    )


async def _run_comparison_workflow(
    request, user_id, conversation_id, organisation_id, document_ids, db
):
    from app.services.workflows import run_version_comparison

    await manager.send_to_user(
        user_id=user_id,
        message={"event": "orchestrator_progress", "step": "comparing_versions"},
    )

    result = await run_version_comparison(
        request=request,
        user_id=user_id,
        organisation_id=organisation_id,
        document_ids=document_ids,
        db=db,
    )

    return _finish_workflow(
        "compare_versions", request, conversation_id, result,
        text=result.get("result"), chunks=result.get("chunks"), db=db,
    )


async def _run_aggregation_workflow(
    request, user_id, conversation_id, organisation_id, document_ids, db
):
    from app.services.workflows import run_data_aggregation

    await manager.send_to_user(
        user_id=user_id,
        message={"event": "orchestrator_progress", "step": "aggregating_data"},
    )

    result = await run_data_aggregation(
        request=request,
        user_id=user_id,
        organisation_id=organisation_id,
        document_ids=document_ids,
        db=db,
    )

    return _finish_workflow(
        "aggregate_data", request, conversation_id, result,
        text=result.get("result"), chunks=result.get("chunks"), db=db,
    )


async def _run_reference_workflow(
    request, user_id, conversation_id, organisation_id, document_ids, db
):
    from app.services.workflows import run_reference_list

    await manager.send_to_user(
        user_id=user_id,
        message={"event": "orchestrator_progress", "step": "generating_references"},
    )

    # run_reference_list works from document metadata and takes no request
    # text (passing request= raised a TypeError).
    result = await run_reference_list(
        user_id=user_id,
        organisation_id=organisation_id,
        document_ids=document_ids,
        db=db,
    )

    # A reference list cites documents, not chunks, so it has no chunk citations.
    return _finish_workflow(
        "generate_references", request, conversation_id, result,
        text=result.get("result"), chunks=[], db=db,
    )
