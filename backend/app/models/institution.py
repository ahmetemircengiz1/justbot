"""Institutions: the tenant root (Spec 01 §5.1). RLS keys on `id` for this table."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, SmallInteger, String, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

INSTITUTION_STATUSES = ("pending", "active", "suspended", "ended")


class Institution(Base):
    __tablename__ = "institutions"
    __table_args__ = (
        CheckConstraint("status IN (" + ", ".join(f"'{s}'" for s in INSTITUTION_STATUSES) + ")", name="status"),
        CheckConstraint("slug ~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$'", name="slug_shape"),
        CheckConstraint("monthly_token_budget >= 0", name="budget_non_negative"),
        CheckConstraint(
            "student_number_format IS NULL OR (student_number_format ~ '^[#A-Za-z0-9./-]{1,32}$' "
            "AND length(student_number_format) - length(replace(student_number_format, '#', '')) >= 6)",
            name="student_number_format",
        ),
        CheckConstraint("conversation_retention_days BETWEEN 1 AND 90", name="conversation_retention_days"),
        CheckConstraint(
            "(status = 'ended') = (ended_at IS NOT NULL) AND (data_deleted_at IS NULL OR status = 'ended')"
            " AND (owners_notified_at IS NULL OR data_deleted_at IS NOT NULL)",
            name="ended",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    allowed_email_domains: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    plan: Mapped[str] = mapped_column(String(32), server_default=text("'pilot'"))
    monthly_token_budget: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    # SEC-030: masked as [OGRENCI_NO]; a template compiled by services/privacy/pii.py.
    student_number_format: Mapped[str | None] = mapped_column(Text, nullable=True)
    # SEC-132: masked conversations are deleted this many days after they start (at most 90).
    conversation_retention_days: Mapped[int] = mapped_column(SmallInteger, server_default=text("90"))
    # SEC-135: the contract ended (keys revoked, nothing answers); the data goes after the
    # export window, then `data_deleted_at` is stamped. The row stays for the audit chain.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    data_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    owners_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
