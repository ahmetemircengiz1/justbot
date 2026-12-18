"""Chat models: conversations, messages, query traces, feedback, bot vocabulary, knowledge gaps (Spec 01 §5.3-5.4).

Mirrors migration 013; RLS, grants and the reasons for the composite foreign
keys live there (and in 008). Text columns hold masked text only (ARC-031).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL, UUID
from sqlalchemy.orm import Mapped, mapped_column

from pgvector.sqlalchemy import Vector
from app.models.base import Base
from app.models.content import EMBEDDING_DIMENSIONS

CHANNELS = ("widget", "hosted", "api")
LANGUAGES = ("tr", "en")
ROLES = ("user", "assistant")
REFUSAL_REASONS = (
    "low_relevance",
    "model_no_answer",
    "grounding_failed",
    "out_of_scope",
    "input_guard",
    "output_guard",
    "search_only",
    "interrupted",  # an answer the client left, the time limit cut or an outage stopped (#95)
)
PIPELINES = ("j0", "j1", "j2", "j3", "j5")
QUERY_CLASSES = ("i1", "i2", "i3", "i4", "i5", "i6")
MAX_MESSAGE_CHARS = 8000
RATINGS = ("up", "down")
FEEDBACK_REASONS = ("wrong", "incomplete", "irrelevant", "outdated", "other")  # RAG-140
MAX_FEEDBACK_COMMENT_CHARS = 500
MAX_TERM_CHARS = 64


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _institution_fk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE"))


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("id", "institution_id"),
        UniqueConstraint("id", "institution_id", "bot_id"),
        ForeignKeyConstraint(["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE"),
        # Deleting a widget keeps its conversations and clears only the link (migration 017).
        ForeignKeyConstraint(
            ["widget_id", "institution_id"],
            ["widgets.id", "widgets.institution_id"],
            ondelete="SET NULL (widget_id)",
        ),
        CheckConstraint(_in("channel", CHANNELS), name="channel"),
        CheckConstraint(_in("language", LANGUAGES), name="language"),
        CheckConstraint("anon_subject_hash ~ '^[0-9a-f]{64}$'", name="subject"),
        CheckConstraint("public_id ~ '^cnv_[0-9A-Za-z]{22}$'", name="public_id"),
        CheckConstraint("expires_at > started_at", name="expiry"),
        Index("ix_conversations_bot_id", "bot_id"),
        Index("ix_conversations_expires_at", "expires_at"),
        Index("ix_conversations_widget_id", "widget_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = _institution_fk()
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    widget_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    channel: Mapped[str] = mapped_column(String(8))
    anon_subject_hash: Mapped[str] = mapped_column(String(64))
    language: Mapped[str] = mapped_column(String(8), server_default=sql("'tr'"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("id", "institution_id"),
        UniqueConstraint("id", "institution_id", "bot_id"),
        ForeignKeyConstraint(
            ["conversation_id", "institution_id"],
            ["conversations.id", "conversations.institution_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["conversation_id", "institution_id", "bot_id"],
            ["conversations.id", "conversations.institution_id", "conversations.bot_id"],
            ondelete="CASCADE",
            name="fk_messages_conversation_bot",
        ),
        CheckConstraint(_in("role", ROLES), name="role"),
        CheckConstraint(f"char_length(text_masked) <= {MAX_MESSAGE_CHARS}", name="text"),
        CheckConstraint("jsonb_typeof(citations) = 'array'", name="citations"),
        CheckConstraint(
            "refusal_reason IS NULL OR (role = 'assistant' AND " + _in("refusal_reason", REFUSAL_REASONS) + ")",
            name="refusal",
        ),
        CheckConstraint("public_id ~ '^msg_[0-9A-Za-z]{22}$'", name="public_id"),
        Index("ix_messages_conversation_id_created_at", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    institution_id: Mapped[uuid.UUID] = _institution_fk()
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    role: Mapped[str] = mapped_column(String(10))
    text_masked: Mapped[str] = mapped_column(Text)
    citations: Mapped[list[Any]] = mapped_column(JSONB, server_default=sql("'[]'::jsonb"))
    refusal_reason: Mapped[str | None] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QueryTrace(Base):
    __tablename__ = "query_traces"
    __table_args__ = (
        ForeignKeyConstraint(
            ["message_id", "institution_id"], ["messages.id", "messages.institution_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["message_id", "institution_id", "bot_id"],
            ["messages.id", "messages.institution_id", "messages.bot_id"],
            ondelete="CASCADE",
            name="fk_query_traces_message_bot",
        ),
        ForeignKeyConstraint(["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE"),
        CheckConstraint(_in("pipeline_j", PIPELINES), name="pipeline"),
        CheckConstraint("query_class_i IS NULL OR " + _in("query_class_i", QUERY_CLASSES), name="class"),
        CheckConstraint("router_confidence IS NULL OR router_confidence BETWEEN 0 AND 1", name="confidence"),
        CheckConstraint(
            "tokens_in >= 0 AND tokens_out >= 0 AND cost_micro_usd >= 0 AND total_ms >= 0"
            " AND (ttft_ms IS NULL OR ttft_ms >= 0)",
            name="counts",
        ),
        CheckConstraint(
            "jsonb_typeof(retrieved) = 'array' AND jsonb_typeof(rerank_scores) = 'array'"
            " AND jsonb_typeof(timings_ms) = 'object'",
            name="json",
        ),
        CheckConstraint(
            "jsonb_typeof(model_params) = 'object' AND pg_column_size(model_params) <= 2048", name="model_params"
        ),
        Index("ix_query_traces_bot_id_created_at", "bot_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)
    institution_id: Mapped[uuid.UUID] = _institution_fk()
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    pipeline_j: Mapped[str] = mapped_column(String(4))
    query_class_i: Mapped[str | None] = mapped_column(String(4))
    router_confidence: Mapped[float | None] = mapped_column(REAL)
    cache_hit: Mapped[bool] = mapped_column(Boolean, server_default=sql("false"))
    retrieved: Mapped[list[Any]] = mapped_column(JSONB, server_default=sql("'[]'::jsonb"))
    rerank_scores: Mapped[list[Any]] = mapped_column(JSONB, server_default=sql("'[]'::jsonb"))
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    model_id: Mapped[str | None] = mapped_column(String(80))
    model_params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql("'{}'::jsonb"))  # RAG-093
    tokens_in: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    tokens_out: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    cost_micro_usd: Mapped[int] = mapped_column(BigInteger, server_default=sql("0"))
    timings_ms: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql("'{}'::jsonb"))
    flags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    guard_flags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    ttft_ms: Mapped[int | None] = mapped_column(Integer)
    total_ms: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Feedback(Base):
    """One rating per answer (RAG-140); the comment is masked before it is stored (migration 019)."""

    __tablename__ = "feedback"
    __table_args__ = (
        ForeignKeyConstraint(
            ["message_id", "institution_id"], ["messages.id", "messages.institution_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["message_id", "institution_id", "bot_id"],
            ["messages.id", "messages.institution_id", "messages.bot_id"],
            ondelete="CASCADE",
            name="fk_feedback_message_bot",
        ),
        CheckConstraint(_in("rating", RATINGS), name="rating"),
        CheckConstraint(
            "reason_code IS NULL OR (rating = 'down' AND " + _in("reason_code", FEEDBACK_REASONS) + ")",
            name="reason",
        ),
        CheckConstraint(
            f"comment_masked IS NULL OR (rating = 'down' AND char_length(comment_masked) <= {MAX_FEEDBACK_COMMENT_CHARS})",
            name="comment",
        ),
        Index("ix_feedback_bot_id_created_at", "bot_id", "created_at"),
    )

    message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    institution_id: Mapped[uuid.UUID] = _institution_fk()
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    rating: Mapped[str] = mapped_column(String(4))
    reason_code: Mapped[str | None] = mapped_column(String(16))
    comment_masked: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BotVocabulary(Base):
    __tablename__ = "bot_vocabulary"
    __table_args__ = (
        ForeignKeyConstraint(["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE"),
        CheckConstraint(f"char_length(term_folded) BETWEEN 2 AND {MAX_TERM_CHARS}", name="term"),
        CheckConstraint("frequency > 0", name="frequency"),
        Index(
            "ix_bot_vocabulary_trgm",
            "term_folded",
            postgresql_using="gin",
            postgresql_ops={"term_folded": "gin_trgm_ops"},
        ),
    )

    institution_id: Mapped[uuid.UUID] = _institution_fk()
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    term_folded: Mapped[str] = mapped_column(String(MAX_TERM_CHARS), primary_key=True)
    frequency: Mapped[int] = mapped_column(Integer)


class AnswerCache(Base):
    """One cached answer (migration 014; RAG-070...RAG-074). Masked text only."""

    __tablename__ = "answer_cache"
    __table_args__ = (
        ForeignKeyConstraint(["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE"),
        CheckConstraint(_in("language", LANGUAGES), name="language"),
        CheckConstraint("content_version >= 0", name="version"),
        CheckConstraint(
            "char_length(question_masked) <= 2000 AND char_length(answer_text) <= 8000", name="text"
        ),
        CheckConstraint("jsonb_typeof(citations) = 'array'", name="citations"),
        CheckConstraint("expires_at > created_at", name="expiry"),
        Index(
            "ix_answer_cache_scope",
            "bot_id",
            "content_version",
            "prompt_version",
            "pipeline",
            "model_id",
            "embedding_model",
            "language",
        ),
        Index("ix_answer_cache_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    institution_id: Mapped[uuid.UUID] = _institution_fk()
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    content_version: Mapped[int] = mapped_column(Integer)
    prompt_version: Mapped[str] = mapped_column(String(40))
    pipeline: Mapped[str] = mapped_column(String(16))  # the answer's length class: a short answer is no long one
    model_id: Mapped[str] = mapped_column(String(80))
    embedding_model: Mapped[str] = mapped_column(String(80))
    language: Mapped[str] = mapped_column(String(8))
    question_masked: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    answer_text: Mapped[str] = mapped_column(Text)
    citations: Mapped[list[Any]] = mapped_column(JSONB, server_default=sql("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


GAP_STATUSES = ("open", "resolved")
# Refusals for want of an answer: these mark a knowledge gap (RAG-141). Guard refusals, search-only
# replies and interrupted answers do not.
GAP_REFUSAL_REASONS = ("low_relevance", "model_no_answer", "grounding_failed", "out_of_scope")


class KnowledgeGap(Base):
    """A cluster of questions the bot could not answer (migration 022; RAG-141). No question text:
    the members point at the messages."""

    __tablename__ = "knowledge_gaps"
    __table_args__ = (
        UniqueConstraint("id", "institution_id", "bot_id"),
        ForeignKeyConstraint(["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE"),
        CheckConstraint("public_id ~ '^gap_[0-9A-Za-z]{22}$'", name="public_id"),
        CheckConstraint(_in("status", GAP_STATUSES), name="status"),
        CheckConstraint(
            "(status = 'open' AND resolved_at IS NULL AND resolved_by IS NULL AND resolved_document_id IS NULL)"
            " OR (status = 'resolved' AND resolved_at IS NOT NULL AND resolved_by IS NOT NULL)",
            name="resolution",
        ),
        Index("ix_knowledge_gaps_bot_id_status", "bot_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = _institution_fk()
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    embedding_model: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(10), server_default=sql("'open'"))
    resolved_document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    resolved_by: Mapped[str | None] = mapped_column(String(40))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeGapMember(Base):
    """One unanswered answer in a gap, with the question before it; without a gap, an answer looked at
    that cannot be clustered (migration 022)."""

    __tablename__ = "knowledge_gap_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["answer_message_id", "institution_id", "bot_id"],
            ["messages.id", "messages.institution_id", "messages.bot_id"],
            ondelete="CASCADE",
            name="fk_knowledge_gap_members_answer",
        ),
        ForeignKeyConstraint(
            ["question_message_id", "institution_id", "bot_id"],
            ["messages.id", "messages.institution_id", "messages.bot_id"],
            ondelete="CASCADE",
            name="fk_knowledge_gap_members_question",
        ),
        ForeignKeyConstraint(
            ["gap_id", "institution_id", "bot_id"],
            ["knowledge_gaps.id", "knowledge_gaps.institution_id", "knowledge_gaps.bot_id"],
            ondelete="CASCADE",
            name="fk_knowledge_gap_members_gap",
        ),
        CheckConstraint(
            "(gap_id IS NULL AND embedding IS NULL)"
            " OR (gap_id IS NOT NULL AND embedding IS NOT NULL AND question_message_id IS NOT NULL)",
            name="placed",
        ),
        Index("ix_knowledge_gap_members_gap_id", "gap_id"),
    )

    answer_message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    # Both None: looked at, cannot be clustered (no question, an empty one, rejected by the provider).
    question_message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    gap_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    institution_id: Mapped[uuid.UUID] = _institution_fk()
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    # Its own question's embedding (masked text); goes with the member, so with the conversation.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
