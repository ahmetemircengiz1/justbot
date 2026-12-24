"""Platform switches (OPS-073). Mirrors migration 030; policies and grants live there."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

SWITCHES = ("search_only",)


class PlatformSwitch(Base):
    __tablename__ = "platform_switches"
    __table_args__ = (CheckConstraint("name IN ('search_only')", name="name"),)

    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=sql("false"))
    reason: Mapped[str] = mapped_column(String(500), server_default=sql("''"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
