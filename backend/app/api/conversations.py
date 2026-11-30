import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, get_rls_db
from app.models.conversation import Conversation, ConversationTurn, Query
from app.models.organisation import User
from app.models.output import Output
from app.services.attribution import attribution_flags
from app.services.conversation_service import conversation_title
from app.services.document_lifecycle import annotate_citations

router = APIRouter(prefix="/conversations", tags=["conversations"])


def _iso(dt):
    return dt.isoformat() if dt else None


@router.get("/")
async def list_conversations(
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    """
    The user's conversation history, most recently active first. Conversations
    with no saved turns (e.g. a request that failed) are left out. Untitled
    conversations from before titles were saved use their first question.
    """
    turn_stats = (
        db.query(
            ConversationTurn.conversation_id.label("conversation_id"),
            func.count(ConversationTurn.id).label("turn_count"),
            func.max(ConversationTurn.created_at).label("last_turn_at"),
        )
        .group_by(ConversationTurn.conversation_id)
        .subquery()
    )

    rows = (
        db.query(Conversation, turn_stats.c.turn_count, turn_stats.c.last_turn_at)
        .join(turn_stats, turn_stats.c.conversation_id == Conversation.id)
        .filter(
            Conversation.user_id == current_user.id,
            Conversation.is_active == True,
        )
        .order_by(
            func.greatest(Conversation.updated_at, turn_stats.c.last_turn_at).desc()
        )
        .all()
    )

    # First question for conversations saved before titles existed.
    untitled = [conv.id for conv, _, _ in rows if not conv.title]
    first_questions = {}
    if untitled:
        first_questions = dict(
            db.query(ConversationTurn.conversation_id, ConversationTurn.content)
            .filter(
                ConversationTurn.conversation_id.in_(untitled),
                ConversationTurn.role == "user",
            )
            .distinct(ConversationTurn.conversation_id)
            .order_by(ConversationTurn.conversation_id, ConversationTurn.turn_index.asc())
            .all()
        )

    return [
        {
            "id": str(conv.id),
            "title": conv.title
            or conversation_title(first_questions.get(conv.id) or "Untitled conversation"),
            "status": conv.status,
            "turn_count": turn_count,
            "created_at": _iso(conv.created_at),
            "updated_at": _iso(max(conv.updated_at, last_turn_at)),
        }
        for conv, turn_count, last_turn_at in rows
    ]


@router.get("/{conversation_id}")
async def get_conversation(
    conversation_id: uuid.UUID,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.user_id == current_user.id,
        )
        .first()
    )

    if not conversation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        )

    return {
        "id": str(conversation.id),
        "title": conversation.title,
        "sources": conversation.sources,
        "status": conversation.status,
        "created_at": _iso(conversation.created_at),
        "updated_at": _iso(conversation.updated_at),
    }


@router.get("/{conversation_id}/messages")
async def get_conversation_messages(
    conversation_id: uuid.UUID,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.user_id == current_user.id,
        )
        .first()
    )

    if not conversation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        )

    turns = (
        db.query(ConversationTurn)
        .filter(ConversationTurn.conversation_id == conversation_id)
        .order_by(ConversationTurn.turn_index.asc())
        .all()
    )

    # Older turns (saved before citations were stored on the turn) fall back to
    # their Query record's citations - loaded in one query, not one per turn.
    legacy_query_ids = [
        t.query_id for t in turns if t.role == "assistant" and t.query_id and not t.citations
    ]
    legacy_citations = {}
    if legacy_query_ids:
        legacy_citations = dict(
            db.query(Query.id, Query.citations).filter(Query.id.in_(legacy_query_ids)).all()
        )

    output_ids = [t.output_id for t in turns if t.output_id]
    outputs = {}
    if output_ids:
        outputs = {
            o.id: o
            for o in db.query(Output).filter(
                Output.id.in_(output_ids), Output.user_id == current_user.id
            )
        }

    messages = []
    for turn in turns:
        message = {
            "id": str(turn.id),
            "role": turn.role,
            "content": turn.content,
            "turn_index": turn.turn_index,
            "intent": turn.intent,
            "is_summary": turn.is_summary,
            "created_at": _iso(turn.created_at),
        }

        if turn.role == "assistant":
            # Copies: annotating must not touch the stored JSON.
            message["citations"] = [
                dict(c)
                for c in (turn.citations or legacy_citations.get(turn.query_id) or [])
            ]
            output = outputs.get(turn.output_id) if turn.output_id else None
            if output:
                meta = output.output_metadata or {}
                message["output"] = {
                    "id": str(output.id),
                    "label": meta.get("output_type_label")
                    or output.output_type.replace("_", " ").title(),
                    "is_permanent": output.is_permanent,
                    "expires_at": _iso(output.expires_at),
                }

        messages.append(message)

    # Citations of archived or deleted documents say so and open nothing.
    annotate_citations(db, [m["citations"] for m in messages if "citations" in m])
    # Sentences to check for attribution (computed, so older answers get it too).
    for m in messages:
        if "citations" in m:
            m["attribution_flags"] = attribution_flags(m["content"], m["citations"])

    return {
        "conversation_id": str(conversation_id),
        "title": conversation.title,
        "sources": conversation.sources,
        "messages": messages,
    }


@router.delete("/{conversation_id}", status_code=204)
async def archive_conversation(
    conversation_id: uuid.UUID,
    db: Session = Depends(get_rls_db),
    current_user: User = Depends(get_current_user),
):
    conversation = (
        db.query(Conversation)
        .filter(
            Conversation.id == conversation_id,
            Conversation.user_id == current_user.id,
            Conversation.is_active == True,
        )
        .first()
    )

    if not conversation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        )

    conversation.is_active = False
    db.commit()
