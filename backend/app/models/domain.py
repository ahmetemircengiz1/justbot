"""Verified domains (Spec 01 §5, ING-080). Mirrors migration 026; RLS and grants live there."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

VERIFICATION_METHODS = ("dns_txt", "meta")


class Domain(Base):
    __tablename__ = "domains"
    __table_args__ = (
        UniqueConstraint("id", "institution_id"),
        UniqueConstraint("institution_id", "hostname"),
        CheckConstraint("public_id ~ '^dom_[0-9A-Za-z]{22}$'", name="public_id"),
        CheckConstraint("hostname ~ '^[a-z0-9.-]+$'", name="hostname"),
        CheckConstraint("verification_method IN ('dns_txt', 'meta')", name="method"),
        CheckConstraint("last_error IS NULL OR last_error IN ('not_found', 'unreachable')", name="error"),
        CheckConstraint("failures >= 0", name="failures"),
        Index("ix_domains_next_check_at", "next_check_at", postgresql_where=sql("next_check_at IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE")
    )
    hostname: Mapped[str] = mapped_column(String(253))
    verification_method: Mapped[str] = mapped_column(String(16))
    token: Mapped[str] = mapped_column(String(64))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(16))
    failures: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
