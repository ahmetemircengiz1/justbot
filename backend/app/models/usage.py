"""Daily usage per bot and the monthly summaries sent (OPS-080). Mirrors migration 031; policies
and grants live there."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class UsageDaily(Base):
    __tablename__ = "usage_daily"
    __table_args__ = (
        CheckConstraint(
            "questions >= 0 AND answered >= 0 AND refused >= 0 AND refused_without_llm BETWEEN 0 AND refused"
            " AND search_only >= 0 AND interrupted >= 0 AND cache_hits >= 0 AND tokens_in >= 0 AND tokens_out >= 0"
            " AND (cost_micro_usd IS NULL OR cost_micro_usd >= 0)",
            name="counts",
        ),
        Index("ix_usage_daily_institution_id_day", "institution_id", "day"),
    )

    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE"), primary_key=True
    )
    bot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)  # no FK: kept after a delete
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    questions: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    answered: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    refused: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    refused_without_llm: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    search_only: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    interrupted: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    cache_hits: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    tokens_in: Mapped[int] = mapped_column(BigInteger, server_default=sql("0"))
    tokens_out: Mapped[int] = mapped_column(BigInteger, server_default=sql("0"))
    cost_micro_usd: Mapped[int | None] = mapped_column(BigInteger)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsageReport(Base):
    __tablename__ = "usage_reports"
    __table_args__ = (CheckConstraint("period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'", name="period"),)

    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE"), primary_key=True
    )
    period: Mapped[str] = mapped_column(String(7), primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
