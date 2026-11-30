import uuid

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.sql import func

from app.core.database import Base


class Conversation(Base):
    __tablename__ = "conversations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    organisation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organisations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    title = Column(String(255), nullable=True)
    # Sources the conversation answers from: "law", "documents" or "both".
    # Saved so follow-up questions use the same sources. Null = not chosen yet.
    sources = Column(String(20), nullable=True)
    status = Column(String(50), nullable=False, default="active")
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Query(Base):
    __tablename__ = "queries"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    organisation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organisations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=True)
    citations = Column(JSONB, nullable=False, default=list)
    chunks_used = Column(ARRAY(UUID(as_uuid=True)), nullable=False, default=list)
    document_ids = Column(ARRAY(UUID(as_uuid=True)), nullable=False, default=list)
    query_type = Column(String(50), nullable=True)
    model_used = Column(String(100), nullable=True)
    sources = Column(String(20), nullable=True)
    tokens_input = Column(Integer, nullable=False, default=0)
    tokens_output = Column(Integer, nullable=False, default=0)
    # Prompt caching: input tokens read from / written to the cache. These are
    # in addition to tokens_input, which counts only uncached input tokens.
    tokens_cache_read = Column(Integer, nullable=False, default=0)
    tokens_cache_write = Column(Integer, nullable=False, default=0)
    # Citations the model made to sources it was not given; removed from the
    # answer, kept here for review.
    invalid_citations = Column(JSONB, nullable=False, default=list)
    cost_usd = Column(Numeric(10, 6), nullable=False, default=0)
    duration_ms = Column(Integer, nullable=True)
    status = Column(String(50), nullable=False, default="processing")
    user_rating = Column(Integer, nullable=True)
    user_feedback = Column(Text, nullable=True)
    faithfulness_score = Column(Numeric(4, 3), nullable=True)
    relevance_score = Column(Numeric(4, 3), nullable=True)
    evaluated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class ConversationTurn(Base):
    __tablename__ = "conversation_turns"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    query_id = Column(
        UUID(as_uuid=True),
        ForeignKey("queries.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # Set on assistant turns produced by output generation; the turn's content
    # is the output text, and this links to the saved Output.
    output_id = Column(
        UUID(as_uuid=True),
        ForeignKey("outputs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    role = Column(String(20), nullable=False)
    content = Column(Text, nullable=False)
    turn_index = Column(Integer, nullable=False)
    is_summary = Column(Boolean, nullable=False, default=False)
    # Which path produced this exchange (query, risk_analysis, generate_output,
    # extract_clauses, compare_versions, aggregate_data, generate_references).
    intent = Column(String(50), nullable=True)
    # Citations for assistant turns, stored on the turn so every path reopens
    # the same way.
    citations = Column(JSONB, nullable=False, default=list, server_default="[]")
    created_at = Column(DateTime, nullable=False, server_default=func.now())
