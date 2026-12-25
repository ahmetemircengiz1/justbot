"""Institution API keys (Spec 01 §5, SEC-090, SEC-091). Mirrors migration 025; RLS, grants and the
key lookup live there."""

from __future__ import annotations

import ipaddress
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint, func
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import ARRAY, CIDR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

API_KEY_SCOPES = ("chat", "sources:write")
MAX_KEY_BOTS = 50
MAX_KEY_NETWORKS = 20


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("id", "institution_id"),
        UniqueConstraint("key_hash"),
        UniqueConstraint("previous_key_hash"),
        CheckConstraint("public_id ~ '^key_[0-9A-Za-z]{22}$'", name="public_id"),
        CheckConstraint("octet_length(key_hash) = 32", name="key_hash"),
        CheckConstraint(
            "(previous_key_hash IS NULL) = (previous_valid_until IS NULL)"
            " AND (previous_key_hash IS NULL OR octet_length(previous_key_hash) = 32)",
            name="previous",
        ),
        CheckConstraint("cardinality(scopes) > 0 AND scopes <@ ARRAY['chat', 'sources:write']", name="scopes"),
        CheckConstraint(f"cardinality(bot_ids) <= {MAX_KEY_BOTS}", name="bots"),
        CheckConstraint(f"cardinality(ip_allowlist) <= {MAX_KEY_NETWORKS}", name="ips"),
        CheckConstraint("rate_limit_per_min IS NULL OR rate_limit_per_min > 0", name="rate"),
        Index("ix_api_keys_institution_id_created_at", "institution_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(120))
    key_prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[bytes] = mapped_column(LargeBinary)
    previous_key_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    previous_valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    bot_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(UUID(as_uuid=True)), server_default=sql("'{}'"))
    ip_allowlist: Mapped[list[ipaddress.IPv4Network | ipaddress.IPv6Network]] = mapped_column(
        ARRAY(CIDR), server_default=sql("'{}'")
    )
    rate_limit_per_min: Mapped[int | None] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(40))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
