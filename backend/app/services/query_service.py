import logging
import uuid
from typing import AsyncGenerator, List, Optional

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.agent import AgentTrajectory
from app.models.conversation import Conversation, ConversationTurn, Query
from app.models.document import Document
from app.services.answer_sources import (
    SOURCE_DOCUMENTS,
    decline_hint,
    decline_message,
    has_conflict,
    is_decline,
)
from app.services.attribution import attribution_flags
from app.services.claude_service import generate_referenced_answer
from app.services.conversation_service import save_exchange
from app.services.referenced_answers import (
    assign_ids,
    build_sources_xml,
    check_citations,
    strip_citation_marks,
)
from app.services.query_classifier import classify_query
from app.services.websocket_service import manager

settings = get_settings()
logger = logging.getLogger(__name__)


async def get_conversation_history(
    conversation_id: uuid.UUID,
    user_id: uuid.UUID,
    tier: str,
    db: Session,
) -> List[dict]:
    turns_by_tier = {
        "free": 5,
        "starter": 8,
        "professional": 10,
        "enterprise": 15,
    }
    max_turns = turns_by_tier.get(tier, 5)

    turns = (
        db.query(ConversationTurn)
        .filter(ConversationTurn.conversation_id == conversation_id)
        .order_by(ConversationTurn.turn_index.desc())
        .limit(max_turns)
        .all()
    )

    turns = list(reversed(turns))

    history = []
    for turn in turns:
        content = turn.content
        if turn.role == "assistant":
            # [L1]/[D2] ids belonged to that turn's sources, not this one's.
            content = strip_citation_marks(content)
        history.append({"role": turn.role, "content": content})

    return history


def get_chunk_metadata(chunk_ids: List[str], db: Session) -> dict:
    from app.models.processing import Chunk

    chunks = (
        db.query(Chunk)
        .filter(Chunk.id.in_([uuid.UUID(cid) for cid in chunk_ids]))
        .all()
    )

    return {
        str(chunk.id): {
            "page_number": chunk.page_number,
            "chunk_index": chunk.chunk_index,
        }
        for chunk in chunks
    }


def get_document_filenames(
    document_ids: List[str], db: Session, active_only: bool = False
) -> dict:
    """Filenames by document id; with active_only, deleted documents are left out."""
    filters = [Document.id.in_([uuid.UUID(did) for did in document_ids])]
    if active_only:
        filters.append(Document.is_active == True)  # noqa: E712
    documents = db.query(Document).filter(*filters).all()

    return {str(doc.id): doc.filename for doc in documents}


def get_document_upload_dates(document_ids: List[str], db: Session) -> dict:
    """Upload date (YYYY-MM-DD) by document id, shown to the model with each extract."""
    documents = (
        db.query(Document.id, Document.created_at)
        .filter(Document.id.in_([uuid.UUID(did) for did in document_ids]))
        .all()
    )
    return {str(i): d.date().isoformat() for i, d in documents if d is not None}


def user_has_documents(user_id: uuid.UUID, db: Session) -> bool:
    """True if the user has at least one processed document to search."""
    return (
        db.query(Document.id)
        .filter(
            Document.user_id == user_id,
            Document.is_active == True,  # noqa: E712
            Document.status == "ready",
        )
        .first()
        is not None
    )


async def process_query(
    question: str,
    conversation_id: uuid.UUID,
    user_id: uuid.UUID,
    organisation_id: uuid.UUID,
    tier: str,
    db: Session,
    document_ids: List[str] = None,
    result: Optional[dict] = None,
    sources: str = SOURCE_DOCUMENTS,
    has_documents: bool = True,
) -> AsyncGenerator[str, None]:
    # `result`, if given, is filled with query_id, answer and citations once the
    # answer is complete, so the HTTP response can carry it as a fallback for
    # clients that missed the WebSocket stream.
    # `sources` ("law", "documents" or "both") has already been resolved by the
    # caller (answer_sources.resolve_sources), so it never asks for documents
    # the user doesn't have.
    # Step 1 - classify query
    query_type, top_k = await classify_query(question)

    # Steps 2-5 - retrieval agent handles complexity assessment, embedding,
    # semantic search, BM25, RRF and iterative retrieval over the chosen
    # sources, and merges split parts of one law paragraph
    from app.agents.retrieval_agent import retrieve

    merged_chunks, trajectory, was_successful = await retrieve(
        question=question,
        query_type=query_type,
        user_id=str(user_id),
        organisation_id=str(organisation_id) if organisation_id else None,
        top_k=top_k,
        document_ids=document_ids,
        sources=sources,
    )

    # Step 6 - enrich document chunks with page and filename (law results
    # carry their reference, url and title in their payload already).
    # Deleting a document only marks it inactive and leaves its vectors in
    # Qdrant, so drop results from documents that are no longer active.
    doc_chunks = [c for c in merged_chunks if c.get("source") == SOURCE_DOCUMENTS]
    doc_filenames = (
        get_document_filenames(
            list({c["document_id"] for c in doc_chunks}), db, active_only=True
        )
        if doc_chunks
        else {}
    )
    merged_chunks = [
        c
        for c in merged_chunks
        if c.get("source") != SOURCE_DOCUMENTS or c["document_id"] in doc_filenames
    ]
    doc_chunks = [c for c in doc_chunks if c["document_id"] in doc_filenames]
    chunk_ids = [c["chunk_id"] for c in doc_chunks]
    document_id_list = list({c["document_id"] for c in doc_chunks})

    chunk_metadata = get_chunk_metadata(chunk_ids, db) if chunk_ids else {}
    upload_dates = get_document_upload_dates(document_id_list, db) if document_id_list else {}

    for chunk in doc_chunks:
        meta = chunk_metadata.get(chunk["chunk_id"], {})
        chunk["page_number"] = meta.get("page_number")
        chunk["chunk_index"] = meta.get("chunk_index", chunk.get("chunk_index"))
        chunk["filename"] = doc_filenames.get(chunk["document_id"], "Unknown")
        chunk["uploaded"] = upload_dates.get(chunk["document_id"])

    # Every result gets the id the model cites it by: L1.. for law, D1.. for
    # the user's documents
    results = assign_ids(merged_chunks)

    # Step 7 - get conversation history
    history = await get_conversation_history(
        conversation_id=conversation_id,
        user_id=user_id,
        tier=tier,
        db=db,
    )

    # Step 8 - create query record
    query_record = Query(
        conversation_id=conversation_id,
        user_id=user_id,
        organisation_id=organisation_id,
        question=question,
        query_type=query_type.value,
        model_used=settings.MODEL_ANSWER,
        status="processing",
        sources=sources,
        document_ids=[uuid.UUID(did) for did in document_id_list],
        chunks_used=[uuid.UUID(cid) for cid in chunk_ids],
    )
    db.add(query_record)
    db.commit()

    # Log agent trajectory - store both successful and failed paths
    # so we can calculate success rate in the evaluation framework
    trajectory_record = AgentTrajectory(
        query_id=query_record.id,
        user_id=user_id,
        agent_name="retrieval_agent",
        steps=trajectory,
        tools_used=["embed_single", "search_sources", "bm25_search", "rrf_merge"],
        iterations=len(trajectory),
        was_successful=was_successful,
    )
    db.add(trajectory_record)
    db.commit()

    async def send_token(token: str) -> None:
        await manager.send_to_user(
            user_id=str(user_id),
            message={
                "event": "query_token",
                "token": token,
                "query_id": str(query_record.id),
            },
        )

    # Step 9 - stream the answer. With no sources found there is nothing to
    # answer from, so decline honestly without calling the model.
    full_answer = ""
    usage: dict = {}

    if not results:
        full_answer = decline_message(sources, has_documents)
        await send_token(full_answer)
        yield full_answer
    else:
        async for token in generate_referenced_answer(
            question=question,
            sources_xml=build_sources_xml(results),
            conversation_history=history,
            usage=usage,
        ):
            full_answer += token
            await send_token(token)
            yield token

        # The model declined: add which other source options to try.
        if is_decline(full_answer):
            hint = decline_hint(sources, has_documents)
            if hint and hint not in full_answer:
                extra = f" {hint}"
                full_answer += extra
                await send_token(extra)
                yield extra

    # Step 10 - check citations: keep only ids the model was given, build the
    # displayed citations (law links via format_citation/citation_link), and
    # record anything removed
    answer, citations, invalid = check_citations(full_answer, results)
    sources_differ = has_conflict(answer)
    # Flag for review only: the answer is not rewritten.
    attribution = attribution_flags(answer, citations)
    if attribution:
        logger.warning(
            "Attribution flags: query %s: %s",
            query_record.id,
            [(f["reason"], f["sentence"][:120]) for f in attribution],
        )
    if sources_differ:
        # Logged for review: which question, and which sources were cited.
        logger.info(
            "Sources differ: query %s cites %s",
            query_record.id,
            [c.get("id") for c in citations],
        )

    query_record.answer = answer
    query_record.citations = citations
    query_record.invalid_citations = invalid
    query_record.tokens_input = usage.get("input_tokens", 0)
    query_record.tokens_output = usage.get("output_tokens", 0)
    query_record.tokens_cache_read = usage.get("cache_read_tokens", 0)
    query_record.tokens_cache_write = usage.get("cache_write_tokens", 0)
    query_record.status = "completed"
    db.commit()

    # Step 11 - store the exchange as conversation turns
    save_exchange(
        db=db,
        conversation_id=conversation_id,
        question=question,
        answer=answer,
        intent="query",
        citations=citations,
        query_id=query_record.id,
    )

    if result is not None:
        result.update(
            query_id=str(query_record.id),
            answer=answer,
            citations=citations,
            sources=sources,
            invalid_citations=invalid,
            sources_differ=sources_differ,
            attribution_flags=attribution,
            usage=usage,
        )

    # Step 12 - notify completion via WebSocket. The checked answer is sent
    # too: it replaces the streamed text if any citation had to be removed.
    await manager.send_to_user(
        user_id=str(user_id),
        message={
            "event": "query_complete",
            "query_id": str(query_record.id),
            "answer": answer,
            "citations": citations,
            "sources_differ": sources_differ,
            "attribution_flags": attribution,
        },
    )
