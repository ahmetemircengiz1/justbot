"""Widget models: widgets and the bots each offers (Spec 01 §5, SEC-090, SEC-092).

Mirrors migration 017; RLS, grants and the public lookups live there.
"""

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
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

WIDGET_STATUSES = ("active", "disabled")
HUMAN_CHECK_MODES = ("invisible", "always")
MAX_ALLOWED_ORIGINS = 20
MAX_WIDGET_BOTS = 10


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class Widget(Base):
    __tablename__ = "widgets"
    __table_args__ = (
        UniqueConstraint("id", "institution_id"),
        UniqueConstraint("key_hash"),
        CheckConstraint("public_id ~ '^wdg_[0-9A-Za-z]{22}$'", name="public_id"),
        CheckConstraint(_in("status", WIDGET_STATUSES), name="status"),
        CheckConstraint(_in("human_check_mode", HUMAN_CHECK_MODES), name="human_check_mode"),
        CheckConstraint("octet_length(key_hash) = 32", name="key_hash"),
        CheckConstraint(f"cardinality(allowed_origins) <= {MAX_ALLOWED_ORIGINS}", name="origins"),
        CheckConstraint("privacy_url = '' OR privacy_url ~ '^https://'", name="privacy_url"),
        Index("ix_widgets_institution_id", "institution_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(120))
    allowed_origins: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    theme: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql("'{}'::jsonb"))
    usage_limit: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql("'{}'::jsonb"))
    privacy_url: Mapped[str] = mapped_column(Text, server_default=sql("''"))
    auto_routing: Mapped[bool] = mapped_column(Boolean, server_default=sql("false"))
    direct_access: Mapped[bool] = mapped_column(Boolean, server_default=sql("false"))
    human_check_mode: Mapped[str] = mapped_column(String(16), server_default=sql("'invisible'"))
    status: Mapped[str] = mapped_column(String(16), server_default=sql("'active'"))
    key_prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[bytes] = mapped_column(LargeBinary)
    key_rotated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WidgetBot(Base):
    __tablename__ = "widget_bots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["widget_id", "institution_id"], ["widgets.id", "widgets.institution_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["bot_id", "institution_id"], ["bots.id", "bots.institution_id"], ondelete="CASCADE"),
        CheckConstraint(f"position >= 0 AND position < {MAX_WIDGET_BOTS}", name="position"),
        Index("ix_widget_bots_bot_id", "bot_id"),
    )

    widget_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    institution_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    position: Mapped[int] = mapped_column(SmallInteger)
