"""Append-only audit log with a per-institution hash chain (ARC-030).

`chain_index`, `prev_hash`, `row_hash` and `created_at` are always set by the
`audit_log_chain` trigger; values supplied by the application are overwritten.
The app role has no UPDATE/DELETE privilege on this table.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, LargeBinary, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ACTOR_TYPES = ("user", "staff", "system", "api_key")
EMPTY_BYTEA = r"'\x'::bytea"


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        CheckConstraint("actor_type IN (" + ", ".join(f"'{a}'" for a in ACTOR_TYPES) + ")", name="actor_type"),
        UniqueConstraint("institution_id", "chain_index"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="RESTRICT"))
    chain_index: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    actor_type: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(String(128))
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    prev_hash: Mapped[bytes] = mapped_column(LargeBinary, server_default=text(EMPTY_BYTEA))
    row_hash: Mapped[bytes] = mapped_column(LargeBinary, server_default=text(EMPTY_BYTEA))
