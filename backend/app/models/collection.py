"""Shared legislation collections (Spec 01 section 5, ARC-024). Mirrors migration 029; policies
and grants live there."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, func
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

COLLECTION_STATUSES = ("active", "retired")


class Collection(Base):
    __tablename__ = "collections"
    __table_args__ = (
        CheckConstraint("public_id ~ '^col_[0-9A-Za-z]{22}$'", name="public_id"),
        CheckConstraint("key ~ '^[a-z0-9][a-z0-9-]{1,63}$'", name="key"),
        CheckConstraint("official_url ~ '^https://'", name="official_url"),
        CheckConstraint("status IN ('active', 'retired')", name="status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(1000), server_default=sql("''"))
    official_url: Mapped[str] = mapped_column(String(2000))
    effective_date: Mapped[date | None] = mapped_column(Date)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE"), unique=True
    )
    status: Mapped[str] = mapped_column(String(16), server_default=sql("'active'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BotCollection(Base):
    __tablename__ = "bot_collections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE",
            name="fk_bot_collections_bot",
        ),
        Index("ix_bot_collections_collection_id", "collection_id"),
        Index("ix_bot_collections_institution_id", "institution_id"),
    )

    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE")
    )
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    collection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True
    )
    enabled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    enabled_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL", name="fk_bot_collections_enabled_by_users")
    )
