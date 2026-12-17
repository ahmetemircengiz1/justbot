"""Panel dashboard response (Spec 05 section 6.1, issue #112). Aggregates only; the one text is a
masked document title."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel

from app.services.chat.dashboard import Dashboard


class DayOut(BaseModel):
    day: date
    questions: int
    answered: int
    refused: int


class CitedDocumentOut(BaseModel):
    bot_id: str
    bot_name: str
    title: str
    answers: int


class BudgetOut(BaseModel):
    period: str
    used: int
    reserved: int
    limit: int


class DashboardOut(BaseModel):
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
    cost_micro_usd: int | None  # None: no price is set
    daily: list[DayOut]
    top_documents: list[CitedDocumentOut]
    budget: BudgetOut | None


def dashboard_out(d: Dashboard) -> DashboardOut:
    return DashboardOut(
        days=d.days,
        first_day=d.first_day,
        last_day=d.last_day,
        questions=d.questions,
        answered=d.answered,
        refused=d.refused,
        interrupted=d.interrupted,
        search_only=d.search_only,
        thumbs_up=d.thumbs_up,
        thumbs_down=d.thumbs_down,
        traced=d.traced,
        cache_hits=d.cache_hits,
        tokens_in=d.tokens_in,
        tokens_out=d.tokens_out,
        cost_micro_usd=d.cost_micro_usd,
        daily=[DayOut(day=x.day, questions=x.questions, answered=x.answered, refused=x.refused) for x in d.daily],
        top_documents=[CitedDocumentOut(bot_id=x.bot_public_id, bot_name=x.bot_name, title=x.title, answers=x.answers) for x in d.top_documents],
        budget=None if d.budget is None else BudgetOut(
            period=d.budget.period, used=d.budget.used, reserved=d.budget.reserved, limit=d.budget.limit
        ),
    )
