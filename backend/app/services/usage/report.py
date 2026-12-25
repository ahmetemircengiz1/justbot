"""The panel's usage and cost report (OPS-080, OPS-081, issue #161): the institution's last 7 or
30 local days from `usage_daily`, per day and per bot, with the unit economics the LP model
reads (cost per question, cache hit share, refusals without the LLM).

The rows are the worker's hourly computation, so the report lags the dashboard by up to an hour
(`computed_at` says how much). A bot deleted since keeps its usage in the totals; it is listed
without an id or a name.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import and_, func, select

from app.clock import Clock
from app.db import Database, tenant_session
from app.models import Bot
from app.models.usage import UsageDaily
from app.services.chat.dashboard import window
from app.services.identity.members import TenantPrincipal


@dataclass(frozen=True)
class UsageFigures:
    questions: int
    answered: int
    refused: int
    refused_without_llm: int
    search_only: int
    cache_hits: int
    tokens_in: int
    tokens_out: int
    cost_micro_usd: int | None  # None: a day of it has no price

    @property
    def cost_per_question_micro_usd(self) -> int | None:
        if self.cost_micro_usd is None or self.questions == 0:
            return None
        return self.cost_micro_usd // self.questions


@dataclass(frozen=True)
class UsageDay:
    day: date
    figures: UsageFigures


@dataclass(frozen=True)
class UsageBot:
    bot_public_id: str | None  # None: deleted since
    bot_name: str | None
    figures: UsageFigures


@dataclass(frozen=True)
class UsageReportView:
    days: int
    first_day: date
    last_day: date
    computed_at: datetime | None  # None: nothing computed in the window yet
    totals: UsageFigures
    daily: list[UsageDay]
    bots: list[UsageBot]


_ZERO = UsageFigures(0, 0, 0, 0, 0, 0, 0, 0, 0)


def _sums() -> list:  # type: ignore[type-arg]
    """The summed columns, in `UsageFigures` order (the caller drops the cost when a day has none)."""
    return [
        func.coalesce(func.sum(UsageDaily.questions), 0),
        func.coalesce(func.sum(UsageDaily.answered), 0),
        func.coalesce(func.sum(UsageDaily.refused), 0),
        func.coalesce(func.sum(UsageDaily.refused_without_llm), 0),
        func.coalesce(func.sum(UsageDaily.search_only), 0),
        func.coalesce(func.sum(UsageDaily.cache_hits), 0),
        func.coalesce(func.sum(UsageDaily.tokens_in), 0),
        func.coalesce(func.sum(UsageDaily.tokens_out), 0),
        func.coalesce(func.sum(UsageDaily.cost_micro_usd), 0),
    ]


def _figures(values: tuple | list, priced: bool) -> UsageFigures:  # type: ignore[type-arg]
    counts = [int(v) for v in values[:8]]
    cost = values[8]
    return UsageFigures(*counts, int(cost) if priced and cost is not None else None)


class UsageReportService:
    def __init__(self, db: Database, zone: str, clock: Clock) -> None:
        self._db = db
        self._zone = zone
        self._clock = clock

    async def summary(self, ctx: TenantPrincipal, days: int) -> UsageReportView:
        span = window(days, self._clock(), self._zone)
        iid = ctx.institution_id
        in_window = and_(
            UsageDaily.institution_id == iid, UsageDaily.day >= span.first_day, UsageDaily.day <= span.last_day
        )
        no_price = func.count().filter(UsageDaily.cost_micro_usd.is_(None))
        async with tenant_session(self._db, iid, user_id=ctx.user_id) as s:
            total = (await s.execute(select(*_sums(), no_price, func.max(UsageDaily.computed_at)).where(in_window))).one()
            per_day = (
                await s.execute(
                    select(UsageDaily.day, *_sums(), no_price).where(in_window).group_by(UsageDaily.day).order_by(UsageDaily.day)
                )
            ).all()
            per_bot = (
                await s.execute(
                    select(Bot.public_id, Bot.name, *_sums(), no_price)
                    .select_from(UsageDaily)
                    .outerjoin(Bot, and_(Bot.id == UsageDaily.bot_id, Bot.institution_id == iid))
                    .where(in_window)
                    .group_by(UsageDaily.bot_id, Bot.public_id, Bot.name)
                    .order_by(func.sum(UsageDaily.questions).desc(), Bot.name, UsageDaily.bot_id)
                )
            ).all()
        has_rows = total[-1] is not None
        totals = _figures(total[:9], total[9] == 0) if has_rows else _ZERO
        found = {row[0]: _figures(row[1:10], row[10] == 0) for row in per_day}
        # A day without a row had no usage: it costs nothing, priced or not.
        days_in = (span.first_day + timedelta(days=i) for i in range(days))
        daily = [UsageDay(day, found.get(day, _ZERO)) for day in days_in]
        bots = [UsageBot(row[0], row[1], _figures(row[2:11], row[11] == 0)) for row in per_bot]
        return UsageReportView(days, span.first_day, span.last_day, total[-1], totals, daily, bots)
