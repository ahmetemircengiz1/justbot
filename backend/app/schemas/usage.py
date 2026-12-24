"""Panel usage and cost report response (OPS-080, OPS-081, issue #161). Aggregates only; the one
text is a bot's name, set by the institution's own editors."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel

from app.services.usage.report import UsageFigures, UsageReportView


class UsageFiguresOut(BaseModel):
    questions: int
    answered: int
    refused: int
    refused_without_llm: int
    search_only: int
    cache_hits: int
    tokens_in: int
    tokens_out: int
    cost_micro_usd: int | None  # None: no price was set on a day of it
    cost_per_question_micro_usd: int | None


class UsageDayOut(UsageFiguresOut):
    day: date


class UsageBotOut(UsageFiguresOut):
    bot_id: str | None  # None: the bot was deleted since
    bot_name: str | None


class UsageReportOut(BaseModel):
    days: int
    first_day: date
    last_day: date
    computed_at: datetime | None
    totals: UsageFiguresOut
    daily: list[UsageDayOut]
    bots: list[UsageBotOut]


def _figures(f: UsageFigures) -> dict[str, int | None]:
    return {
        "questions": f.questions,
        "answered": f.answered,
        "refused": f.refused,
        "refused_without_llm": f.refused_without_llm,
        "search_only": f.search_only,
        "cache_hits": f.cache_hits,
        "tokens_in": f.tokens_in,
        "tokens_out": f.tokens_out,
        "cost_micro_usd": f.cost_micro_usd,
        "cost_per_question_micro_usd": f.cost_per_question_micro_usd,
    }


def usage_out(r: UsageReportView) -> UsageReportOut:
    return UsageReportOut(
        days=r.days,
        first_day=r.first_day,
        last_day=r.last_day,
        computed_at=r.computed_at,
        totals=UsageFiguresOut(**_figures(r.totals)),
        daily=[UsageDayOut(day=d.day, **_figures(d.figures)) for d in r.daily],
        bots=[UsageBotOut(bot_id=b.bot_public_id, bot_name=b.bot_name, **_figures(b.figures)) for b in r.bots],
    )
