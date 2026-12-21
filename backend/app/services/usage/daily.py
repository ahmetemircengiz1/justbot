"""Daily usage per bot (OPS-080, OPS-081, issue #161).

Every hour the worker recomputes the last `RECOMPUTE_DAYS` local days of every institution from
its messages and their traces and upserts one `usage_daily` row per bot and day: the same input
gives the same rows (idempotent), a pass that dies halfway is completed by the next one, and a
recount never lowers a stored figure (messages purged or erased since were still used).
Each institution is computed in its own tenant session under a transaction-scoped advisory lock
taken with `try`: a second worker skips what the first is doing (OPS-060).

What a row counts, by the message's local day (the content time zone, like the budgets):
- questions: the askers' messages;
- answered / refused / search only / interrupted: the answers, split as the dashboard does;
- refused without the LLM: refusals whose trace billed no token (RAG-050);
- cache hits and tokens: the answers' traces;
- cost: the tokens at the list price of the pass, NULL while no price is set (never a false 0).

Once the previous month is complete, the owners get its summary by mail; the `usage_reports`
row is written before the mail, so a month is mailed at most once.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Any
from datetime import date, datetime, time, timedelta

from sqlalchemy import and_, case, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session
from app.i18n.mail import usage_report_message
from app.models import Institution, Membership, User
from app.models.chat import Message, QueryTrace
from app.models.usage import UsageDaily, UsageReport
from app.providers.mailer import Mailer
from app.services.chat.dashboard import INTERRUPTED, NOT_REFUSALS, SEARCH_ONLY, Prices
from app.services.limits.quota import _zone
from app.services.ops.schedule import Partial

logger = logging.getLogger(__name__)

RECOMPUTE_DAYS = 3  # today and the two days before: late traces and the day turning over
USAGE_EVERY = timedelta(hours=1)
_LOCK_SPACE = 6002  # advisory lock namespace of usage passes
_COUNTS = (
    "questions",
    "answered",
    "refused",
    "refused_without_llm",
    "search_only",
    "interrupted",
    "cache_hits",
    "tokens_in",
    "tokens_out",
)
_INSTITUTIONS = text("SELECT institution_id FROM usage_institutions()")
_TRY_LOCK = text("SELECT pg_try_advisory_xact_lock(:space, hashtext(:key))")


@dataclass(frozen=True)
class MonthTotals:
    questions: int
    answered: int
    refused: int
    refused_without_llm: int
    cache_hits: int
    tokens_in: int
    tokens_out: int
    cost_micro_usd: int | None


def previous_period(today: date) -> tuple[str, date, date]:
    """The month before `today`'s: its `YYYY-MM` label, first and last day."""
    last = today.replace(day=1) - timedelta(days=1)
    first = last.replace(day=1)
    return f"{first.year:04d}-{first.month:02d}", first, last


class UsageAggregator:
    def __init__(self, db: Database, prices: Prices, zone: str, clock: Clock, mailer: Mailer | None) -> None:
        self._db = db
        self._prices = prices
        self._zone = _zone(zone)
        self._clock = clock
        self._mailer = mailer

    async def run_once(self) -> int:
        """One pass over every institution; returns the rows written. When every institution
        failed the run fails (ScheduledJobStale); when some did, it returns `Partial`, so the
        scheduler records a backlog (ScheduledJobBacklog) while the healthy ones stay current."""
        async with unscoped_session(self._db) as s:
            institutions = list((await s.execute(_INSTITUTIONS)).scalars())
        written, failed = 0, 0
        for institution_id in institutions:
            try:
                written += await self.compute(institution_id)
                await self.report(institution_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # one institution never stops the others
                failed += 1
                logger.exception("usage_pass_failed institution_id=%s", institution_id)
        if failed and failed == len(institutions):
            raise RuntimeError(f"usage pass failed for all {failed} institutions")
        return Partial(written) if failed else written

    async def compute(self, institution_id: uuid.UUID) -> int:
        """Recount the last `RECOMPUTE_DAYS` local days; 0 when another worker holds the
        institution (it is doing the same)."""
        today = self._clock().astimezone(self._zone).date()
        async with tenant_session(self._db, institution_id) as s:
            if not await self._lock(s, institution_id):
                return 0
            return await self._recount(s, institution_id, today - timedelta(days=RECOMPUTE_DAYS - 1), today)

    async def _lock(self, s: AsyncSession, institution_id: uuid.UUID) -> bool:
        return bool((await s.execute(_TRY_LOCK, {"space": _LOCK_SPACE, "key": str(institution_id)})).scalar_one())

    async def _recount(
        self, s: AsyncSession, institution_id: uuid.UUID, first: date, last: date, *, keep_price: bool = False
    ) -> int:
        """Upsert the days `first`..`last` from the messages still kept; returns the rows.
        `keep_price` leaves a stored day's priced tokens at the price they were computed at."""
        now = self._clock()
        since = datetime.combine(first, time(), self._zone)
        until = datetime.combine(last + timedelta(days=1), time(), self._zone)
        local_day = func.date(func.timezone(self._zone.key, Message.created_at)).label("day")
        assistant = Message.role == "assistant"
        refused = and_(assistant, Message.refusal_reason.is_not(None), Message.refusal_reason.not_in(NOT_REFUSALS))
        no_tokens = func.coalesce(QueryTrace.tokens_in, 0) + func.coalesce(QueryTrace.tokens_out, 0) == 0
        rows = (
            await s.execute(
                select(
                    Message.bot_id,
                    local_day,
                    func.count().filter(Message.role == "user"),
                    func.count().filter(and_(assistant, Message.refusal_reason.is_(None))),
                    func.count().filter(refused),
                    func.count().filter(and_(refused, no_tokens)),
                    func.count().filter(Message.refusal_reason == SEARCH_ONLY),
                    func.count().filter(Message.refusal_reason == INTERRUPTED),
                    func.count().filter(QueryTrace.cache_hit.is_(True)),
                    func.coalesce(func.sum(QueryTrace.tokens_in), 0),
                    func.coalesce(func.sum(QueryTrace.tokens_out), 0),
                )
                .outerjoin(
                    QueryTrace,
                    and_(QueryTrace.message_id == Message.id, QueryTrace.institution_id == Message.institution_id),
                )
                .where(
                    Message.institution_id == institution_id,
                    Message.created_at >= since,
                    Message.created_at < until,
                )
                .group_by(Message.bot_id, local_day)
            )
        ).all()
        for bot_id, day, questions, answered, refusals, no_llm, search_only, interrupted, hits, t_in, t_out in rows:
            values = {
                "questions": int(questions),
                "answered": int(answered),
                "refused": int(refusals),
                "refused_without_llm": int(no_llm),
                "search_only": int(search_only),
                "interrupted": int(interrupted),
                "cache_hits": int(hits),
                "tokens_in": int(t_in),
                "tokens_out": int(t_out),
                "cost_micro_usd": self._prices.cost(int(t_in), int(t_out)),
                "computed_at": now,
            }
            stmt = insert(UsageDaily).values(institution_id=institution_id, bot_id=bot_id, day=day, **values)
            await s.execute(
                stmt.on_conflict_do_update(
                    index_elements=["institution_id", "bot_id", "day"], set_=self._kept(stmt, now, keep_price=keep_price)
                )
            )
        return len(rows)

    async def _recount_month(self, s: AsyncSession, institution_id: uuid.UUID, first: date, last: date) -> None:
        """Every day of the month again, one bounded query per day: a day the hourly passes
        missed or counted only in part is brought up to what retention still keeps. Never lower,
        and a stored day keeps the price its tokens were computed at."""
        day = first
        while day <= last:
            await self._recount(s, institution_id, day, day, keep_price=True)
            day += timedelta(days=1)
        # Days stored before a price was set whose messages retention has removed since: priced
        # from their stored tokens, so one such day does not leave the month's cost unknown.
        priced = self._cost(UsageDaily.tokens_in, UsageDaily.tokens_out)
        if priced is not None:
            await s.execute(
                update(UsageDaily)
                .where(
                    UsageDaily.institution_id == institution_id,
                    UsageDaily.day >= first,
                    UsageDaily.day <= last,
                    UsageDaily.cost_micro_usd.is_(None),
                )
                .values(cost_micro_usd=priced)
            )

    def _kept(self, stmt: Any, now: datetime, *, keep_price: bool = False) -> dict[str, Any]:
        """What a recount writes over a stored day: never less than it held. A retention purge (an
        institution may keep conversations for a single day) or an erasure removes messages, not
        the usage they were; the cost follows the kept tokens at the pass's price."""
        new, old = stmt.excluded, UsageDaily.__table__.c
        kept: dict[str, Any] = {name: func.greatest(old[name], new[name]) for name in _COUNTS}
        kept["cost_micro_usd"] = self._cost(kept["tokens_in"], kept["tokens_out"])
        if keep_price:
            # Tokens counted before keep their price; only tokens found since take today's. A day
            # never priced takes today's price for all; without a price the stored cost stays.
            extra = self._cost(
                func.greatest(new.tokens_in - old.tokens_in, 0), func.greatest(new.tokens_out - old.tokens_out, 0)
            )
            if extra is None:
                # No price now: tokens found since make the cost unknown, never a known undercount.
                grew = or_(new.tokens_in > old.tokens_in, new.tokens_out > old.tokens_out)
                kept["cost_micro_usd"] = case((grew, None), else_=old.cost_micro_usd)
            else:
                kept["cost_micro_usd"] = case(
                    (old.cost_micro_usd.is_(None), kept["cost_micro_usd"]), else_=old.cost_micro_usd + extra
                )
        kept["computed_at"] = now
        return kept

    def _cost(self, tokens_in: Any, tokens_out: Any) -> Any:
        """Micro-dollars at the pass's list price (rounded half up, as `Prices.cost`); None
        without a price."""
        if self._prices.input_per_mtok <= 0 or self._prices.output_per_mtok <= 0:
            return None
        return (tokens_in * self._prices.input_per_mtok + tokens_out * self._prices.output_per_mtok + 500_000) // 1_000_000

    async def report(self, institution_id: uuid.UUID) -> bool:
        """Mail the owners the previous month's summary once; True when it was mailed now."""
        if self._mailer is None:
            return False
        today = self._clock().astimezone(self._zone).date()
        if today.day < RECOMPUTE_DAYS:
            return False  # the month's last day is still being recounted (late traces)
        period, first, last = previous_period(today)
        async with tenant_session(self._db, institution_id) as s:
            # Under the institution's lock, so no recount runs meanwhile; the whole month is
            # counted again first: a month the hourly passes missed (a worker down for days, the
            # first month after the rollout) is filled from what retention still keeps.
            if not await self._lock(s, institution_id):
                return False  # the next pass tries again
            claimed = (
                await s.execute(
                    insert(UsageReport)
                    .values(institution_id=institution_id, period=period, sent_at=self._clock())
                    .on_conflict_do_nothing()
                    .returning(UsageReport.period)
                )
            ).scalar_one_or_none()
            if claimed is None:
                return False
            await self._recount_month(s, institution_id, first, last)
            totals = await month_totals(s, institution_id, first, last)
            name = (await s.execute(select(Institution.name).where(Institution.id == institution_id))).scalar_one()
            owners = list(
                (
                    await s.execute(
                        select(User.email)
                        .join(Membership, Membership.user_id == User.id)
                        .where(Membership.institution_id == institution_id, Membership.role == "owner")
                    )
                ).scalars()
            )
        if totals.questions == 0 and totals.tokens_in + totals.tokens_out == 0:
            return False  # nothing to report: the month is marked, no mail
        sent = False
        for owner in owners:  # each on their own: one failing address never stops the others
            try:
                await self._mailer.send(usage_report_message(to=owner, institution_name=name, period=period, totals=totals))
                sent = True
            except Exception as exc:  # best effort per owner; logged without the address
                logger.warning("usage_report_mail_failed institution_id=%s error=%s", institution_id, type(exc).__name__)
        return sent


async def month_totals(session: AsyncSession, institution_id: uuid.UUID, first: date, last: date) -> MonthTotals:
    cost = func.coalesce(func.sum(UsageDaily.cost_micro_usd), 0)
    priced_all = func.count().filter(UsageDaily.cost_micro_usd.is_(None)) == 0
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(UsageDaily.questions), 0),
                func.coalesce(func.sum(UsageDaily.answered), 0),
                func.coalesce(func.sum(UsageDaily.refused), 0),
                func.coalesce(func.sum(UsageDaily.refused_without_llm), 0),
                func.coalesce(func.sum(UsageDaily.cache_hits), 0),
                func.coalesce(func.sum(UsageDaily.tokens_in), 0),
                func.coalesce(func.sum(UsageDaily.tokens_out), 0),
                # A day without a price makes the month's cost unknown, never a partial sum.
                case((priced_all, cost), else_=None),
            ).where(UsageDaily.institution_id == institution_id, UsageDaily.day >= first, UsageDaily.day <= last)
        )
    ).one()
    return MonthTotals(*(int(v) for v in row[:7]), None if row[7] is None else int(row[7]))
