"""Crawl targets and the pages seen (Spec 01 §5). Mirrors migration 027; RLS and grants live there."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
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
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

MAX_TARGET_PAGES = 500  # and the most of one bot (ING-084)
MAX_START_URLS = 10


class CrawlTarget(Base):
    __tablename__ = "crawl_targets"
    __table_args__ = (
        UniqueConstraint("id", "institution_id"),
        UniqueConstraint("source_id"),
        ForeignKeyConstraint(
            ["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE", name="fk_crawl_targets_bot"
        ),
        ForeignKeyConstraint(
            ["domain_id", "institution_id"],
            ["domains.id", "domains.institution_id"],
            ondelete="CASCADE",
            name="fk_crawl_targets_domain",
        ),
        ForeignKeyConstraint(
            ["source_id", "institution_id"],
            ["sources.id", "sources.institution_id"],
            ondelete="CASCADE",
            name="fk_crawl_targets_source",
        ),
        CheckConstraint("public_id ~ '^crw_[0-9A-Za-z]{22}$'", name="public_id"),
        CheckConstraint(f"cardinality(start_urls) BETWEEN 1 AND {MAX_START_URLS}", name="start_urls"),
        CheckConstraint("cardinality(include_patterns) <= 50 AND cardinality(exclude_patterns) <= 50", name="patterns"),
        CheckConstraint(f"max_pages BETWEEN 1 AND {MAX_TARGET_PAGES}", name="max_pages"),
        Index("ix_crawl_targets_bot_id", "bot_id"),
        Index("ix_crawl_targets_domain_id", "domain_id"),
        Index("ix_crawl_targets_next_run_at", "next_run_at", postgresql_where=sql("enabled")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE")
    )
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    domain_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    name: Mapped[str] = mapped_column(String(200))
    start_urls: Mapped[list[str]] = mapped_column(ARRAY(Text))
    include_patterns: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    exclude_patterns: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    is_announcement: Mapped[bool] = mapped_column(Boolean, server_default=sql("false"))
    max_pages: Mapped[int] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=sql("true"))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    last_summary: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrawlPage(Base):
    __tablename__ = "crawl_pages"
    __table_args__ = (
        UniqueConstraint("target_id", "url"),
        ForeignKeyConstraint(
            ["target_id", "institution_id"],
            ["crawl_targets.id", "crawl_targets.institution_id"],
            ondelete="CASCADE",
            name="fk_crawl_pages_target",
        ),
        ForeignKeyConstraint(
            ["document_id", "institution_id"],
            ["documents.id", "documents.institution_id"],
            ondelete="SET NULL (document_id)",
            name="fk_crawl_pages_document",
        ),
        CheckConstraint("consecutive_failures >= 0", name="failures"),
        Index("ix_crawl_pages_document_id", "document_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE")
    )
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    url: Mapped[str] = mapped_column(String(2000))
    etag: Mapped[str | None] = mapped_column(String(500))
    last_modified: Mapped[str | None] = mapped_column(String(100))
    content_hash: Mapped[str | None] = mapped_column(String(64))
    last_status: Mapped[int | None] = mapped_column(Integer)
    consecutive_failures: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
