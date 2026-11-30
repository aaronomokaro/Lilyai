"""
Shared conversation persistence for every answer path.

Each path (query, output generation, risk analysis, clause extraction, version
comparison, data aggregation, reference list) ends the same way: build
citations from the [Document: X, Page: N, Chunk: N] marks in its text with
build_citations(), then record the exchange with save_exchange(). That keeps
conversation history and reopening identical whichever path answered.
"""

import uuid
from typing import List, Optional, Union

from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from app.models.conversation import Conversation, ConversationTurn

TITLE_MAX_LENGTH = 80


def as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _as_uuid(value: Union[str, uuid.UUID, None]) -> Optional[uuid.UUID]:
    if value is None or isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def enrich_chunks(chunks: List[dict], db: Session) -> List[dict]:
    """Add filename, page_number and the stored chunk_index to retrieved chunks."""
    from app.services.query_service import (
        get_chunk_metadata,
        get_document_filenames,
        get_document_upload_dates,
    )

    if not chunks:
        return chunks

    chunk_metadata = get_chunk_metadata([c["chunk_id"] for c in chunks], db)
    doc_filenames = get_document_filenames(
        list({c["document_id"] for c in chunks}), db
    )
    upload_dates = get_document_upload_dates(list({c["document_id"] for c in chunks}), db)
    for chunk in chunks:
        meta = chunk_metadata.get(chunk["chunk_id"], {})
        chunk["page_number"] = meta.get("page_number")
        if meta.get("chunk_index") is not None:
            chunk["chunk_index"] = meta["chunk_index"]
        chunk["filename"] = doc_filenames.get(chunk["document_id"], "Unknown")
        chunk["uploaded"] = upload_dates.get(chunk["document_id"])
    return chunks


def build_citations(content: str, chunks: List[dict]) -> List[dict]:
    """
    Citations from the [Document: X, Page: N, Chunk: N] marks in `content`,
    enriched with document_id and the chunk text from the retrieved chunks so
    the frontend can show and link sources. Deduplicated, in order of first
    appearance.
    """
    from app.services.claude_service import extract_citations

    by_key = {
        (c.get("filename"), as_int(c.get("page_number")), as_int(c.get("chunk_index"))): c
        for c in chunks
    }
    citations, seen = [], set()
    for cit in extract_citations(content):
        key = (cit["filename"], as_int(cit["page_number"]), as_int(cit["chunk_index"]))
        if key in seen:
            continue
        seen.add(key)
        chunk = by_key.get(key, {})
        citations.append(
            {
                "filename": key[0],
                "page_number": key[1],
                "chunk_index": key[2],
                "document_id": chunk.get("document_id"),
                "text": (chunk.get("content") or "")[:500],
            }
        )
    return citations


def conversation_title(question: str) -> str:
    """A conversation's title: its first question, on one line, trimmed."""
    title = " ".join(question.split())
    if len(title) <= TITLE_MAX_LENGTH:
        return title
    return title[: TITLE_MAX_LENGTH - 1].rstrip() + "…"


def save_exchange(
    db: Session,
    conversation_id: Union[str, uuid.UUID],
    question: str,
    answer: str,
    intent: str,
    citations: Optional[List[dict]] = None,
    query_id: Union[str, uuid.UUID, None] = None,
    output_id: Union[str, uuid.UUID, None] = None,
) -> None:
    """
    Record one question and its answer as the next two turns of a conversation,
    mark the conversation as just active, and title it from its first question.
    """
    conv_id = _as_uuid(conversation_id)
    q_id = _as_uuid(query_id)
    o_id = _as_uuid(output_id)

    turn_count = (
        db.query(ConversationTurn)
        .filter(ConversationTurn.conversation_id == conv_id)
        .count()
    )
    db.add(
        ConversationTurn(
            conversation_id=conv_id,
            query_id=q_id,
            role="user",
            content=question,
            turn_index=turn_count,
            intent=intent,
            citations=[],
        )
    )
    db.add(
        ConversationTurn(
            conversation_id=conv_id,
            query_id=q_id,
            output_id=o_id,
            role="assistant",
            content=answer,
            turn_index=turn_count + 1,
            intent=intent,
            citations=citations or [],
        )
    )

    conversation = db.query(Conversation).filter(Conversation.id == conv_id).first()
    if conversation:
        conversation.updated_at = func.now()
        if not conversation.title:
            conversation.title = conversation_title(question)

    db.commit()


# --- Risk analysis -----------------------------------------------------------

_CHECKED_LABELS = {
    "no_risk_identified": "no risk identified",
    "cannot_be_assessed": "cannot be assessed",
}


def format_risk_findings(result: dict) -> str:
    """Render analyse_risks() output as readable answer text with citation marks."""
    findings = result.get("findings") or []
    checked = result.get("checked_categories") or []
    failed = result.get("failed_agents") or []

    sections = []

    if findings:
        n = len(findings)
        sections.append(f"Risk analysis found {n} risk{'s' if n != 1 else ''}.")
        for i, f in enumerate(findings, 1):
            line = f"{i}. [{f.get('severity', 'Low')}] {f.get('title', '').strip()}"
            body = f.get("finding", "").strip()
            citation = f.get("citation", "").strip()
            sections.append("\n".join(part for part in (line, f"{body} {citation}".strip()) if part))
    else:
        sections.append("Risk analysis found no risks in the selected documents.")

    if checked:
        lines = ["Also checked:"]
        for c in checked:
            category = c.get("category", "").strip()
            if not category:
                continue
            outcome = _CHECKED_LABELS.get(c.get("result", ""), c.get("result", "").replace("_", " "))
            note = c.get("note", "").strip()
            lines.append(f"• {category}: {outcome}" + (f". {note}" if note else ""))
        if len(lines) > 1:
            sections.append("\n".join(lines))

    if failed:
        sections.append(
            "Note: the " + ", ".join(failed) + " review could not be completed, "
            "so these findings may be incomplete."
        )

    return "\n\n".join(sections)
