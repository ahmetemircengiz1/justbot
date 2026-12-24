"""Conflicts between passages of a bot (ING-060). Mirrors migration 028; RLS and grants live there."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, UniqueConstraint, func
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

CONFLICT_KINDS = ("date", "amount", "percent", "duration", "count")
CONFLICT_STATUSES = ("open", "resolved", "dismissed")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class Conflict(Base):
    __tablename__ = "conflicts"
    __table_args__ = (
        UniqueConstraint("chunk_a", "chunk_b", "kind", "topic", name="uq_conflicts_pair"),
        ForeignKeyConstraint(
            ["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE", name="fk_conflicts_bot"
        ),
        CheckConstraint("public_id ~ '^cfl_[0-9A-Za-z]{22}$'", name="public_id"),
        CheckConstraint("chunk_a < chunk_b", name="order"),
        CheckConstraint(_in("kind", CONFLICT_KINDS), name="kind"),
        CheckConstraint(_in("status", CONFLICT_STATUSES), name="status"),
        CheckConstraint("(status = 'open') = (resolved_at IS NULL)", name="resolved"),
        Index("ix_conflicts_bot_id_status", "bot_id", "status"),
        Index("ix_conflicts_chunk_b", "chunk_b"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE")
    )
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    chunk_a: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chunks.id", ondelete="CASCADE", name="fk_conflicts_chunk_a")
    )
    chunk_b: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chunks.id", ondelete="CASCADE", name="fk_conflicts_chunk_b")
    )
    kind: Mapped[str] = mapped_column(String(16))
    topic: Mapped[str] = mapped_column(String(32))
    value_a: Mapped[str] = mapped_column(String(64))
    value_b: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), server_default=sql("'open'"))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL", name="fk_conflicts_resolved_by_users")
    )
