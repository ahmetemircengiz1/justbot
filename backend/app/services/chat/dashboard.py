"""The panel's dashboard (Spec 05 section 6.1, issue #112): the institution's last 7 or 30 days
for every member.

What it counts, over the local days of the window (the content time zone, like the budgets):
- questions: the askers' messages;
- answered / refused / interrupted / search only: the answers. An interrupted answer (the asker
  left, the time limit or an outage cut it, #111) and a search-only one (the model was unavailable or
  the budget was used up)
  are no refusal by the bot, so each is counted on its own, outside the shares;
- thumbs up / down: the ratings of the window's answers;
- cache hits and tokens: the query traces of the window's answers;
- cost: those tokens at the configured list price. No trace row carries a cost yet, so the price
  of today is applied to the whole window; with no price set the cost is left out (None), never
  shown as a false zero;
- the most cited documents: until topic clustering exists (M10), the documents the answers cited
  most stand in for "the most asked topics" (docs/kararlar/2026-12-17-panel-gosterge.md);
- the budget: what the institution's month billed on the quota ledger against its ceiling, and
  what the ledger's gate counts (billed plus the estimates of calls in flight). The
  ledger counts every paid call of the institution (chat, test console, ingestion), not only the
  window's answers. When Redis cannot answer, the budget is left out and the rest is returned.

Only conversations the conversation screen shows are counted: an expired one (past
`expires_at`, waiting for the retention purge) is not. Every figure is an aggregate; the only
text returned is a document title, masked on the way out like every text of the panel.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql.expression import type_coerce

from app.clock import Clock
from app.db import Database, tenant_session
from app.models import Bot, Institution
from app.models.chat import Conversation, Feedback, Message, QueryTrace
from app.services.chat.service import parse_student_format
from app.services.identity.members import TenantPrincipal
from app.services.limits.base import LimiterUnavailable
from app.services.limits.quota import QuotaScope, QuotaSettings, TokenLedger, _zone, budgets_for
from app.services.privacy import pii

logger = logging.getLogger(__name__)

WINDOWS = (7, 30)
TOP_DOCUMENTS = 5
# Titles are grouped in SQL before they are masked; masking can merge two titles, so a few more
# than shown are read and merged again.
_TOP_READ = 20
TITLE_CHARS = 200
INTERRUPTED = "interrupted"  # the asker left, the time limit or an outage cut it
SEARCH_ONLY = "search_only"  # search results instead: the model was unavailable or the budget used up
# Neither is the bot declining a question: each is counted on its own, outside the shares.
NOT_REFUSALS = (INTERRUPTED, SEARCH_ONLY)


@dataclass(frozen=True)
class DayCounts:
    day: date
    questions: int
    answered: int
    refused: int


@dataclass(frozen=True)
class CitedDocument:
    bot_public_id: str
    bot_name: str
    title: str
    answers: int  # answers in the window that cited it (once per answer)


@dataclass(frozen=True)
class BudgetUse:
    period: str  # YYYY-MM, in the content time zone
    used: int  # tokens billed this month
    reserved: int  # what the ledger's gate counts: billed plus the estimates of calls in flight
    limit: int


@dataclass(frozen=True)
class Dashboard:
    days: int
    first_day: date
    last_day: date
    questions: int
    answered: int
    refused: int
    interrupted: int
    search_only: int
    thumbs_up: int
    thumbs_down: int
    traced: int
    cache_hits: int
    tokens_in: int
    tokens_out: int
    cost_micro_usd: int | None
    daily: list[DayCounts]
    top_documents: list[CitedDocument]
    budget: BudgetUse | None


@dataclass(frozen=True)
class Prices:
    """The LLM's list price, micro-dollars per million tokens; 0 = not set."""

    input_per_mtok: int = 0
    output_per_mtok: int = 0

    def cost(self, tokens_in: int, tokens_out: int) -> int | None:
        """Micro-dollars, rounded half up; None while either price is not set."""
        if self.input_per_mtok <= 0 or self.output_per_mtok <= 0:
            return None
        return (tokens_in * self.input_per_mtok + tokens_out * self.output_per_mtok + 500_000) // 1_000_000


@dataclass(frozen=True)
class Window:
    first_day: date
    last_day: date
    since: datetime  # the first day's local midnight
    until: datetime  # the local midnight after the last day


def window(days: int, now: datetime, zone: str) -> Window:
    """The `days` local days that end today, in `zone`."""
    if days not in WINDOWS:
        raise ValueError("unsupported window")
    tz = _zone(zone)
    today = now.astimezone(tz).date()
    first = today - timedelta(days=days - 1)
    return Window(
        first_day=first,
        last_day=today,
        since=datetime.combine(first, time(), tz),
        until=datetime.combine(today + timedelta(days=1), time(), tz),
    )


def cut_title(title: str) -> str:
    """Masked first, then cut: a cut never splits a span the masker would have found."""
    return title if len(title) <= TITLE_CHARS else title[: TITLE_CHARS - 1] + "…"


def merge_titles(
    rows: list[tuple[str, str, Any, int]], student_format: re.Pattern[str] | None
) -> list[CitedDocument]:
    """Rows of (bot public id, bot name, title, answers). Mask each title, merge the ones of one
    bot that masking made equal, keep the most cited (ties by bot name, then title).

    A citation names its document only by title, so two documents of one bot with the same title
    are one row. Merged titles add their counts: an answer that cited two titles masking made
    equal counts twice (only titles holding personal data merge)."""
    merged: dict[tuple[str, str, str], int] = {}
    for bot_public_id, bot_name, title, count in rows:
        if not isinstance(title, str):
            continue
        masked = pii.mask(title, student_format=student_format).text.strip()
        if not masked:  # blank, or only characters the normalizer drops
            continue
        key = (bot_public_id, bot_name, cut_title(masked))
        merged[key] = merged.get(key, 0) + int(count)
    ranked = sorted(merged.items(), key=lambda item: (-item[1], item[0][1], item[0][2], item[0][0]))
    return [CitedDocument(bot, name, title, count) for (bot, name, title), count in ranked[:TOP_DOCUMENTS]]


class DashboardService:
    def __init__(self, db: Database, ledger: TokenLedger, quota: QuotaSettings, prices: Prices, clock: Clock) -> None:
        self._db = db
        self._ledger = ledger
        self._quota = quota
        self._prices = prices
        self._clock = clock

    async def summary(self, ctx: TenantPrincipal, days: int) -> Dashboard:
        now = self._clock()
        span = window(days, now, self._quota.zone)
        iid = ctx.institution_id
        visible = and_(
            Conversation.id == Message.conversation_id,
            Conversation.institution_id == Message.institution_id,
            Conversation.expires_at > now,
        )
        in_window = and_(Message.institution_id == iid, Message.created_at >= span.since, Message.created_at < span.until)
        answered = and_(Message.role == "assistant", Message.refusal_reason.is_(None))
        refused = and_(
            Message.role == "assistant",
            Message.refusal_reason.is_not(None),
            Message.refusal_reason.not_in(NOT_REFUSALS),
        )
        # The zone the window was computed in (the setting, or UTC if it cannot be loaded), so the
        # day grouping and the window bounds always agree.
        zone = _zone(self._quota.zone).key
        local_day = func.date(func.timezone(zone, Message.created_at)).label("day")

        async with tenant_session(self._db, iid, user_id=ctx.user_id) as s:
            institution = (
                await s.execute(
                    select(Institution.student_number_format, Institution.monthly_token_budget).where(
                        Institution.id == iid
                    )
                )
            ).one()
            per_day = (
                await s.execute(
                    select(
                        local_day,
                        func.count().filter(Message.role == "user"),
                        func.count().filter(answered),
                        func.count().filter(refused),
                        func.count().filter(Message.refusal_reason == INTERRUPTED),
                        func.count().filter(Message.refusal_reason == SEARCH_ONLY),
                    )
                    .join(Conversation, visible)
                    .where(in_window)
                    .group_by(local_day)
                )
            ).all()
            ratings = (
                await s.execute(
                    select(
                        func.count().filter(Feedback.rating == "up"),
                        func.count().filter(Feedback.rating == "down"),
                    )
                    .select_from(Feedback)
                    .join(
                        Message,
                        and_(Message.id == Feedback.message_id, Message.institution_id == Feedback.institution_id),
                    )
                    .join(Conversation, visible)
                    .where(in_window)
                )
            ).one()
            traces = (
                await s.execute(
                    select(
                        func.count(),
                        func.count().filter(QueryTrace.cache_hit.is_(True)),
                        func.coalesce(func.sum(QueryTrace.tokens_in), 0),
                        func.coalesce(func.sum(QueryTrace.tokens_out), 0),
                    )
                    .select_from(QueryTrace)
                    .join(
                        Message,
                        and_(Message.id == QueryTrace.message_id, Message.institution_id == QueryTrace.institution_id),
                    )
                    .join(Conversation, visible)
                    .where(in_window)
                )
            ).one()
            # One row per cited entry; an entry that is not an object (old or corrupt) is skipped.
            entries = (
                select(
                    Message.id.label("message_id"),
                    Message.bot_id.label("bot_id"),
                    type_coerce(func.jsonb_array_elements(Message.citations), JSONB).label("entry"),
                )
                .join(Conversation, visible)
                .where(in_window, Message.role == "assistant", func.jsonb_typeof(Message.citations) == "array")
                .subquery()
            )
            title = entries.c.entry.op("->>")("title")
            cited = func.count(func.distinct(entries.c.message_id))
            top = (
                await s.execute(
                    select(Bot.public_id, Bot.name, title, cited)
                    .join(Bot, and_(Bot.id == entries.c.bot_id, Bot.institution_id == iid))
                    .where(
                        func.jsonb_typeof(entries.c.entry) == "object",
                        func.jsonb_typeof(entries.c.entry.op("->")("title")) == "string",
                    )
                    .group_by(Bot.public_id, Bot.name, title)
                    .order_by(cited.desc(), Bot.name, title)
                    .limit(_TOP_READ)
                )
            ).all()

        days_found = {row.day: row for row in per_day}
        daily: list[DayCounts] = []
        for offset in range(days):
            day = span.first_day + timedelta(days=offset)
            row = days_found.get(day)
            daily.append(DayCounts(day, *(int(v) for v in row[1:4])) if row else DayCounts(day, 0, 0, 0))
        totals = [sum(int(row[i]) for row in per_day) for i in range(1, 6)]
        student_format = parse_student_format(institution.student_number_format)
        return Dashboard(
            days=days,
            first_day=span.first_day,
            last_day=span.last_day,
            questions=totals[0],
            answered=totals[1],
            refused=totals[2],
            interrupted=totals[3],
            search_only=totals[4],
            thumbs_up=int(ratings[0]),
            thumbs_down=int(ratings[1]),
            traced=int(traces[0]),
            cache_hits=int(traces[1]),
            tokens_in=int(traces[2]),
            tokens_out=int(traces[3]),
            cost_micro_usd=self._prices.cost(int(traces[2]), int(traces[3])),
            daily=daily,
            top_documents=merge_titles([(r[0], r[1], r[2], r[3]) for r in top], student_format),
            budget=await self._budget(iid, int(institution.monthly_token_budget or 0), now),
        )

    async def _budget(self, iid: Any, monthly: int, now: datetime) -> BudgetUse | None:
        scope = QuotaScope(institution_id=str(iid), bot_id="-", institution_monthly=monthly)
        budget = next(b for b in budgets_for(scope, self._quota, now) if b.name == "institution")
        try:
            reserved, used = await self._ledger.usage(budget)
        except LimiterUnavailable:
            return None  # logged by call_redis; the rest of the dashboard still answers
        return BudgetUse(period=budget.key.rsplit(":", 1)[1], used=used, reserved=reserved, limit=budget.limit)
