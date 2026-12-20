"""Which of a widget's bots a question is for (RAG-111, RAG-112).

The question's vector is compared with each bot's profile (`profiles.py`). Routing happens only on
a clear answer: the best bot at or above `route`, ahead of the second by `margin`, with every
profile of the widget known. Anything less sure asks the user: no vector, a profile not built yet
or built by another embedding model, two close bots. No bot at or above `floor` means the question
is for none of them.

Once a conversation has its bot, that bot answers; `better_bot` only names another to suggest.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select

from app.config import Settings
from app.db import Database, tenant_session
from app.models import Bot
from app.models.widget import WidgetBot

CANDIDATES = 3  # RAG-111: the two or three likeliest
ALTERNATIVES = 2  # beside a routed bot


@dataclass(frozen=True)
class RouteSettings:
    """Starting values; calibrated on the golden set's routing questions (OPEN, #132)."""

    route: float = 0.65
    margin: float = 0.05
    floor: float = 0.45
    switch: float = 0.10

    def __post_init__(self) -> None:
        if not 0.0 <= self.floor <= self.route <= 1.0 or not 0.0 < self.margin <= 1.0 or not 0.0 < self.switch <= 1.0:
            raise ValueError("routing thresholds must satisfy 0 <= floor <= route <= 1 and 0 < margin, switch <= 1")

    @classmethod
    def from_settings(cls, settings: Settings) -> RouteSettings:
        return cls(settings.route_threshold, settings.route_margin, settings.route_floor, settings.route_switch_margin)


@dataclass(frozen=True)
class Scored:
    bot_id: uuid.UUID
    public_id: str
    name: str
    score: float | None  # None: nothing to compare with (no profile, or no question vector)
    known: bool = True  # False: its profile is not built yet, or is another model's


@dataclass(frozen=True)
class Route:
    outcome: Literal["routed", "choose", "none"]
    bots: tuple[Scored, ...]  # routed: the bot, then the alternatives; choose, none: what to offer
    confidence: float | None = None


def rank(bots: Sequence[Scored]) -> list[Scored]:
    """Scored bots, best first; then the rest in the widget's order (the sort is stable)."""
    return sorted(bots, key=lambda b: -b.score if _scored(b) else math.inf)  # type: ignore[operator]


def _scored(bot: Scored) -> bool:
    return bot.score is not None and math.isfinite(bot.score)


def decide(bots: Sequence[Scored], settings: RouteSettings) -> Route:
    """`bots`: the widget's published bots, in its order."""
    ranked = rank(bots)
    scored = [b for b in ranked if _scored(b)]
    sure = all(b.known for b in bots)
    if not scored or not sure:
        # The order says little or nothing here: every bot is offered, so the right one is there.
        return Route("choose", tuple(ranked))
    best = scored[0].score
    assert best is not None
    if best < settings.floor:
        return Route("none", tuple(bots))
    second = scored[1].score if len(scored) > 1 else None
    if best >= settings.route and (second is None or best - second >= settings.margin):
        return Route("routed", tuple(ranked[: 1 + ALTERNATIVES]), confidence=round(max(0.0, min(1.0, best)), 3))
    return Route("choose", tuple(ranked[:CANDIDATES]))


def better_bot(bots: Sequence[Scored], current: uuid.UUID, settings: RouteSettings, *, unanswered: bool) -> Scored | None:
    """Another bot the question clearly suits better (RAG-112), or None. After an answer it must
    lead the current bot by `switch`; when the current bot could not answer, being the better
    match is enough. Never a bot that would not be routed to on its own score."""
    scored = [b for b in rank(bots) if _scored(b) and b.bot_id != current]
    own = next((b.score for b in bots if b.bot_id == current and _scored(b)), None)
    if not scored or scored[0].score is None or scored[0].score < settings.route:
        return None
    if not all(b.known for b in bots if b.bot_id == current):
        return None  # its profile is being rebuilt: it may well be the best match
    if own is None:  # the current bot has nothing to compare with: no claim that another is better
        return scored[0] if unanswered else None
    lead = scored[0].score - own
    return scored[0] if (lead > 0 if unanswered else lead >= settings.switch) else None


async def widget_scores(
    db: Database, institution_id: uuid.UUID, widget_id: uuid.UUID, vector: Sequence[float] | None, label: str | None
) -> list[Scored]:
    """The widget's published bots in its order, scored against `vector` (an embedding of the
    model `label`); a profile of another model is never compared (ING-052)."""
    similarity = (1 - Bot.profile_embedding.cosine_distance(list(vector))).label("score") if vector is not None else None
    columns = [Bot.id, Bot.public_id, Bot.name, Bot.profile_model]
    query = (
        select(*columns, *([similarity] if similarity is not None else []))
        .join(WidgetBot, (WidgetBot.bot_id == Bot.id) & (WidgetBot.institution_id == Bot.institution_id))
        .where(WidgetBot.widget_id == widget_id, Bot.institution_id == institution_id, Bot.status == "published")
        .order_by(WidgetBot.position, Bot.id)
    )
    async with tenant_session(db, institution_id) as s:
        rows = (await s.execute(query)).all()
    found = []
    for row in rows:
        known = label is not None and row.profile_model == label
        score = float(row.score) if vector is not None and known and row.score is not None else None
        found.append(Scored(row.id, row.public_id, row.name, score, known))
    return found
