import logging
import re
import uuid
from typing import List, Optional

import anthropic
from sqlalchemy.orm import Session

from app.core.circuit_breaker import anthropic_breaker
from app.core.config import get_settings
from app.models.output import Output
from app.services.attribution import attribution_flags
from app.services.answer_sources import (
    SOURCE_DOCUMENTS,
    SOURCE_LAW,
    CONFLICT_SENTENCE,
    decline_message,
    has_conflict,
    searches_law,
)
from app.services.conversation_service import (
    build_citations,
    enrich_chunks,
    save_exchange,
)
from app.services.websocket_service import manager

settings = get_settings()
logger = logging.getLogger(__name__)

OUTPUT_TYPES = {
    "contract_risk_report": "Contract Risk Report",
    "due_diligence_summary": "Due Diligence Summary",
    "clause_extraction_table": "Clause Extraction Table",
    "data_aggregation_table": "Data Aggregation Table",
    "version_comparison_report": "Version Comparison Report",
    "reference_list": "Reference List",
    "executive_briefing": "Executive Briefing",
}

STORAGE_PERMANENT_TIERS = ["professional", "enterprise"]

OUTPUT_PROMPT = """<role>You are a professional document formatter for a document intelligence platform serving legal and finance professionals. You format findings into structured professional documents. You never add information beyond what is in the source material.</role>

<output_type>{output_type}</output_type>

<output_type_label>{output_type_label}</output_type_label>

<source_material>
{source_material}
</source_material>

<rules>
<rule id="1">Start with an executive summary of 2-3 sentences maximum.</rule>
<rule id="2">Use clear section headings followed by a colon. No markdown symbols like ** or ##.</rule>
<rule id="3">Every claim must retain its original citation in this exact format: [Document: filename, Page: N, Chunk: N]. Never remove or alter citations.</rule>
<rule id="4">Use professional language appropriate for legal and financial professionals.</rule>
<rule id="5">Core sections must always be present. Optional sections only if relevant content exists in the source material.</rule>
<rule id="6">End with a key findings or conclusions section.</rule>
<rule id="7">Return clean plain text only. No markdown formatting symbols.</rule>
<rule id="8">Never add information, opinions, or claims not present in the source material.</rule>
<rule id="9">Length should match the content, not a target word count. A report with 3 supported findings should be short. Do not pad to appear thorough.</rule>
<rule id="10">If the source material is too thin to produce a meaningful {output_type_label}, state this directly at the top: "There is insufficient source material to produce a complete {output_type_label}. The following is based on the limited content available:" and proceed with whatever can be honestly supported.</rule>
</rules>

<task>Format the source material into a professional {output_type_label}. Structure it clearly and ensure every claim retains its citation.</task>

<example>
Executive Summary: This due diligence summary covers three key areas of the target company's commercial agreements, identifying one high-priority liability concern and two areas requiring further review.

Key Contractual Obligations: The primary services agreement includes an uncapped indemnification clause exposing the acquirer to potentially unlimited liability. [Document: services_agreement.pdf, Page: 8, Chunk: 5]

Key Findings: The uncapped indemnification clause should be renegotiated before close. [Document: services_agreement.pdf, Page: 8, Chunk: 5]
</example>"""

# Summaries and briefings that use the law library: the sources are numbered
# like a referenced answer (L1 law, D1 documents) and every claim cites them,
# so the citations are checked and shown exactly as in the chat.
REFERENCED_OUTPUT_PROMPT = """<role>You are LilyAI's report writer for UK tax, legal and finance professionals. You turn the numbered sources below into a professional {output_type_label}. You never add information beyond the sources.</role>

<sources_explained>
type="law": official UK material from the law library. Legislation (such as the VAT Act 1994 and the VAT Regulations 1995) is the law itself; HMRC notices and manuals are HMRC's published guidance on how it applies the law, not law. Each has a formal <reference>.
type="user_document": an extract from a document the user uploaded, with its filename, page and the date it was uploaded.
Each source also has a kind: "legislation", "hmrc_guidance" or "user_document" (see rule 5b).
</sources_explained>

<sources>
{sources_xml}
</sources>

<request>{request}</request>

<rules>
<rule id="1">Start with an executive summary of 2-3 sentences.</rule>
<rule id="2">Use clear section headings followed by a colon. No markdown symbols like ** or ##.</rule>
<rule id="3">CITE EVERY CLAIM with the id of the source that supports it, in square brackets straight after it, exactly as given: [L1], [D2], or [L1][L3] for several. Cite only ids that appear in <sources>. Never write URLs, footnotes or "[Document: ...]" marks. You may name a law source's reference in the sentence (for example "VAT Act 1994, Sch. 8, Group 1") but still cite its id.</rule>
<rule id="4">SOURCES ONLY. Use no outside knowledge, even when you are confident it is correct. If the sources do not cover part of the topic, say: "The selected sources do not fully cover this point."</rule>
<rule id="5">Where legislation and HMRC guidance are both relevant, set out what the legislation says first and then how HMRC's guidance applies it, and make clear which statements are HMRC guidance.</rule>
<rule id="5a">CONFLICTING SOURCES. If sources give different figures, dates or rules on the same point, do not state any one version as fact. Begin that part of the answer with exactly this sentence: "{conflict_sentence}" Then set out each version, saying which source it comes from, and cite each one. Where legislation differs from guidance or from a user document, say that the legislation is the law. Each law source's <last_updated> and each user document's <uploaded> date may be used to say which source is more recent; an upload date is when the user added the document, not the date of its content. Do not guess why the sources differ. Figures one source gives for different periods (for example a table of past thresholds) are not a conflict: give the one that applies, with its date.</rule>
<rule id="5b">ATTRIBUTION. Attribute every statement to the authority its source is, using the source's kind:
- kind="legislation": the law itself. Write "the Act provides", "the Regulations require", "under VAT Act 1994, s.30".
- kind="hmrc_guidance": HMRC's view of how the law applies, not the law and not a court decision. Write "HMRC's guidance says", "VAT Notice 700/1 says", "HMRC's manual explains".
- A guidance source with a <reports_case> element describes a court or tribunal decision. The decision is the court's or tribunal's, not HMRC's, and you have only HMRC's account of it. Write "HMRC's guidance reports that the tribunal in [case] held ...". Never write that HMRC held, ruled, decided or confirmed anything in tribunal or court proceedings.
- kind="user_document": write "your document states" or name the file. Do not present a user document as the law or as HMRC's position.
Only describe a court or tribunal decision if a source reports it.</rule>
<rule id="6">Set out what the sources say. Do not give legal, tax or financial advice or recommend a course of action.</rule>
<rule id="7">Keep conditions, exceptions and notes that change the position.</rule>
<rule id="8">End with a key points section.</rule>
<rule id="9">Return clean plain text only. Length should match the content; do not pad.</rule>
</rules>

<task>Write a {output_type_label} answering the request from these sources, citing every claim.</task>"""

OUTPUT_TYPE_CLASSIFICATION_PROMPT = """You are classifying what type of formatted output a user wants from a document intelligence platform.

<request>{request}</request>

<output_types>
<type id="contract_risk_report">User wants a report specifically on risks in a contract or agreement.</type>
<type id="due_diligence_summary">User wants a due diligence style summary covering multiple areas of a deal or document set.</type>
<type id="clause_extraction_table">User wants specific clauses or fields pulled out into a table or list format.</type>
<type id="data_aggregation_table">User wants data points from multiple documents pulled into one table.</type>
<type id="version_comparison_report">User wants a report showing what changed between document versions.</type>
<type id="reference_list">User wants a bibliography or reference list.</type>
<type id="executive_briefing">General summary request that does not fit any category above.</type>
</output_types>

Respond in this exact format:
<output_type>type_id</output_type>
<confidence>high|medium|low</confidence>"""


def detect_output_type(request: str) -> Optional[str]:
    request_lower = request.lower()

    if any(
        w in request_lower
        for w in ["risk report", "risk analysis report", "contract risk"]
    ):
        return "contract_risk_report"
    if any(w in request_lower for w in ["due diligence", "dd report", "due dil"]):
        return "due_diligence_summary"
    if any(w in request_lower for w in ["clause", "extract clauses", "clause table"]):
        return "clause_extraction_table"
    if any(w in request_lower for w in ["aggregate", "data table", "aggregation"]):
        return "data_aggregation_table"
    if any(w in request_lower for w in ["compare", "version comparison", "changes"]):
        return "version_comparison_report"
    if any(w in request_lower for w in ["reference", "bibliography", "apa", "harvard"]):
        return "reference_list"
    if any(
        w in request_lower
        for w in ["executive briefing", "summary", "brief", "overview"]
    ):
        return "executive_briefing"

    return None


async def detect_output_type_with_fallback(request: str) -> str:
    rule_based_result = detect_output_type(request)
    if rule_based_result:
        return rule_based_result

    client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    response = await client.messages.create(
        model=settings.MODEL_HELPER,
        max_tokens=50,
        messages=[
            {
                "role": "user",
                "content": OUTPUT_TYPE_CLASSIFICATION_PROMPT.format(request=request),
            }
        ],
    )
    raw_text = response.content[0].text.strip()

    type_match = re.search(r"<output_type>(.*?)</output_type>", raw_text)
    confidence_match = re.search(r"<confidence>(.*?)</confidence>", raw_text)

    output_type = type_match.group(1).strip() if type_match else "executive_briefing"
    confidence = (
        confidence_match.group(1).strip().lower() if confidence_match else "low"
    )

    if confidence == "low":
        logger.warning(
            f"Low confidence output type classification: type={output_type}, request={request[:100]}"
        )

    return output_type


async def format_output(
    output_type: str,
    source_material: str,
    filled_prompt: Optional[str] = None,
) -> str:
    client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)

    output_type_label = OUTPUT_TYPES.get(output_type, "Executive Briefing")

    filled_prompt = filled_prompt or OUTPUT_PROMPT.format(
        output_type=output_type,
        output_type_label=output_type_label,
        source_material=source_material,
    )

    async def _call():
        response = await client.messages.create(
            model=settings.MODEL_HELPER,
            max_tokens=4096,
            messages=[{"role": "user", "content": filled_prompt}],
        )
        return response.content[0].text

    return await anthropic_breaker.call(_call)


async def store_output(
    formatted_content: str,
    output_type: str,
    user_id: str,
    organisation_id: Optional[str],
    tier: str,
    db: Session,
    citations: Optional[List[dict]] = None,
    conversation_id: Optional[str] = None,
    sources: Optional[str] = None,
) -> dict:
    # The text is stored in Postgres with the output (no S3 upload).
    output_id = uuid.uuid4()
    is_permanent = tier in STORAGE_PERMANENT_TIERS

    import datetime

    expires_at = None
    if not is_permanent:
        expires_at = datetime.datetime.utcnow() + datetime.timedelta(hours=24)

    from uuid import UUID

    output_record = Output(
        id=output_id,
        user_id=UUID(user_id),
        organisation_id=UUID(organisation_id) if organisation_id else None,
        conversation_id=UUID(conversation_id) if conversation_id else None,
        output_type=output_type,
        format="txt",
        content=formatted_content,
        status="ready",
        is_permanent=is_permanent,
        expires_at=expires_at,
        output_metadata={
            "output_type_label": OUTPUT_TYPES.get(output_type, "Report"),
            "citations": citations or [],
            # Which sources were searched ("law", "documents" or "both"),
            # shown in the downloaded file's header.
            "sources": sources,
        },
    )
    db.add(output_record)
    db.commit()

    return {
        "output_id": str(output_id),
        "output_type": output_type,
        "output_type_label": OUTPUT_TYPES.get(output_type, "Report"),
        "is_permanent": is_permanent,
        "expires_at": expires_at.isoformat() if expires_at else None,
    }


async def generate_output(
    request: str,
    user_id: str,
    organisation_id: Optional[str],
    document_ids: List[str],
    db: Session,
    tier: str = "starter",
    source_material: Optional[str] = None,
    conversation_id: Optional[str] = None,
    sources: str = SOURCE_DOCUMENTS,
    has_documents: bool = True,
) -> dict:
    # From UK tax law alone the only fitting output is a briefing; the
    # document report types (contract risk, clause table, ...) don't apply.
    if sources == SOURCE_LAW:
        output_type = "executive_briefing"
    else:
        output_type = await detect_output_type_with_fallback(request)
    chunks: List[dict] = []

    await manager.send_to_user(
        user_id=user_id,
        message={
            "event": "output_progress",
            "step": "formatting",
            "output_type": output_type,
        },
    )

    if not source_material and searches_law(sources):
        formatted_content, citations = await _referenced_output(
            request=request,
            output_type=output_type,
            user_id=user_id,
            organisation_id=organisation_id,
            document_ids=document_ids,
            db=db,
            sources=sources,
            has_documents=has_documents,
        )
        return await _deliver_output(
            formatted_content, citations, output_type, request,
            user_id, organisation_id, tier, db, conversation_id, sources,
        )

    if not source_material:
        from app.agents.retrieval_agent import retrieve
        from app.services.query_classifier import QueryType

        chunks, _, _ = await retrieve(
            question=request,
            query_type=QueryType.CONCEPTUAL,
            user_id=user_id,
            organisation_id=organisation_id,
            top_k=8,
            document_ids=document_ids,
        )

        enrich_chunks(chunks, db)

        source_material = "\n\n".join(
            [
                f"<source_chunk>\n"
                f"<filename>{c.get('filename', 'Unknown')}</filename>\n"
                f"<page>{c.get('page_number', 'N/A')}</page>\n"
                # The real chunk index, so citations can cite it instead of guessing.
                f"<chunk>{c.get('chunk_index', 'N/A')}</chunk>\n"
                f"<content>{c['content']}</content>\n"
                f"</source_chunk>"
                for c in chunks
            ]
        )

    formatted_content = await format_output(output_type, source_material)
    citations = build_citations(formatted_content, chunks)
    return await _deliver_output(
        formatted_content, citations, output_type, request,
        user_id, organisation_id, tier, db, conversation_id, SOURCE_DOCUMENTS,
    )


async def _referenced_output(
    request: str,
    output_type: str,
    user_id: str,
    organisation_id: Optional[str],
    document_ids: List[str],
    db: Session,
    sources: str,
    has_documents: bool,
) -> "tuple[str, List[dict]]":
    """
    A summary or briefing over the law library (and, for "both", the selected
    documents), with referenced citations checked against the sources given.
    Nothing found: the same honest decline as a query, without the model.
    """
    from app.agents.retrieval_agent import retrieve
    from app.services.query_classifier import QueryType
    from app.services.referenced_answers import (
        assign_ids,
        build_sources_xml,
        check_citations,
    )

    chunks, _, _ = await retrieve(
        question=request,
        query_type=QueryType.CONCEPTUAL,
        user_id=user_id,
        organisation_id=organisation_id,
        top_k=8,
        document_ids=document_ids,
        sources=sources,
    )
    # Law results carry their reference in the payload; only document
    # results need filename and page from the database.
    enrich_chunks([c for c in chunks if c.get("source") == SOURCE_DOCUMENTS], db)
    results = assign_ids(chunks)
    if not results:
        return decline_message(sources, has_documents), []

    prompt = REFERENCED_OUTPUT_PROMPT.format(
        output_type_label=OUTPUT_TYPES.get(output_type, "Executive Briefing"),
        sources_xml=build_sources_xml(results),
        request=request,
        conflict_sentence=CONFLICT_SENTENCE,
    )
    raw = await format_output(output_type, "", filled_prompt=prompt)
    content, citations, invalid = check_citations(raw, results)
    if invalid:
        logger.warning(
            "Output citations removed (not in the sources given): %s", invalid
        )
    flags = attribution_flags(content, citations)
    if flags:
        logger.warning("Attribution flags in output for request %r: %s", request[:80],
                       [(f["reason"], f["sentence"][:120]) for f in flags])
    if has_conflict(content):
        logger.info("Sources differ in output for request %r; cites %s",
                    request[:80], [c.get("id") for c in citations])
    return content, citations


async def _deliver_output(
    formatted_content: str,
    citations: List[dict],
    output_type: str,
    request: str,
    user_id: str,
    organisation_id: Optional[str],
    tier: str,
    db: Session,
    conversation_id: Optional[str],
    sources: Optional[str] = None,
) -> dict:
    # Every generated output is always kept in Outputs...
    output_info = await store_output(
        formatted_content=formatted_content,
        output_type=output_type,
        user_id=user_id,
        organisation_id=organisation_id,
        tier=tier,
        db=db,
        citations=citations,
        conversation_id=conversation_id,
        sources=sources,
    )

    # ...and is also the answer in the conversation, so history and
    # follow-up questions see it like any other response.
    if conversation_id:
        save_exchange(
            db=db,
            conversation_id=conversation_id,
            question=request,
            answer=formatted_content,
            intent="generate_output",
            citations=citations,
            output_id=output_info["output_id"],
        )

    # The chat renders the full text straight from this event.
    await manager.send_to_user(
        user_id=user_id,
        message={
            "event": "output_ready",
            "output_id": output_info["output_id"],
            "output_type_label": output_info["output_type_label"],
            "is_permanent": output_info["is_permanent"],
            "expires_at": output_info["expires_at"],
            "content": formatted_content,
            "citations": citations,
            "attribution_flags": attribution_flags(formatted_content, citations),
        },
    )

    return output_info
