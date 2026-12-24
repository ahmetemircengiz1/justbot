"""The panel's test console (Spec 05 section 6.1, Bot detail > Test console; issue #109).

An editor asks the bot a question from the panel and sees the answer, its citations and a
summary of the pipeline's trace. The bot's own content answers it whether the bot is published
or not ("draft content"), through the same orchestrator the widget uses: the input guard, the
masking, the answer guards and the institution's token budget all apply. Nothing is stored: a
test is no conversation, so the analytics and the knowledge gaps stay the end users'.

The trace is shown without internal ids: a passage is named by its document's public id, title
and the passage's ordinal.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import select

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id
from app.models import Bot, Chunk, Document, DocumentVersion, Institution
from app.services.chat.service import parse_student_format, refusal_out
from app.services.content.bots import BotSettings
from app.services.guard import input_guard
from app.services.identity.members import TenantPrincipal
from app.services.limits.quota import QuotaScope, metered
from app.services.limits.tiers import RateSettings, Tier, TieredLimiter
from app.services.privacy import pii
from app.services.rag.grounding import Completed, Delta, Replace
from app.services.rag.orchestrator import Ask, BotProfile, Cached, Done, Refused, Trace
from app.services.rag.retrieval import bot_chunks

logger = logging.getLogger(__name__)

WINDOW = timedelta(minutes=1)
MAX_TRACE_PASSAGES = 50


@dataclass(frozen=True)
class Passage:
    document_id: str | None
    document_title: str | None
    ordinal: int | None
    score: float | None
    similarity: float | None
    rerank_score: float | None


@dataclass(frozen=True)
class ConsoleAnswer:
    text: str
    refused: bool
    reason: str | None
    refusal: dict[str, Any] | None
    citations: list[dict[str, Any]]
    pii_masked: bool
    language: str
    trace: Trace
    passages: list[Passage]


class TestConsole:
    """Ask a bot from the panel. `chat` is read on every call for its orchestrator, so the
    console always uses the one the widget uses (none: 503)."""

    __test__ = False  # not a pytest class

    def __init__(self, db: Database, clock: Clock, limiter: TieredLimiter, chat: Any, rates: RateSettings, per_minute: int) -> None:
        self._db = db
        self._clock = clock
        self._limiter = limiter
        self._chat = chat
        self._rates = rates
        self._per_minute = per_minute

    async def ask(
        self, ctx: TenantPrincipal, bot_public_id: str, question: str, language: Literal["tr", "en"] | None
    ) -> ConsoleAnswer:
        orchestrator = self._chat.orchestrator
        if orchestrator is None:
            logger.error("console_without_providers")
            raise ProblemError(503, "service_degraded")
        if not is_public_id(bot_public_id, "bot"):
            raise ProblemError(404, "not_found")
        # Counted before any lookup, as the chat does: per member, and on the platform, institution
        # and bot tiers the widget shares, so tests cannot crowd out the end users or pass the
        # platform's ceiling on the providers.
        decision = await self._limiter.hit(
            [
                Tier("global", "all", self._rates.global_per_minute, WINDOW),
                Tier("institution", str(ctx.institution_id), self._rates.institution_per_minute, WINDOW),
                Tier("subject", f"console:{ctx.user_id}", self._per_minute, WINDOW),
            ]
        )
        if not decision.allowed:
            raise ProblemError(429, "rate_limited", decision.headers())
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            row = (
                await s.execute(
                    select(
                        Bot.id,
                        Bot.name,
                        Bot.settings,
                        Bot.content_version,
                        Bot.languages,
                        Institution.name.label("institution_name"),
                        Institution.student_number_format,
                        Institution.monthly_token_budget,
                    )
                    .join(Institution, Institution.id == Bot.institution_id)
                    .where(Bot.institution_id == ctx.institution_id, Bot.public_id == bot_public_id)
                )
            ).one_or_none()
        if row is None:
            raise ProblemError(404, "not_found")
        bot_tier = await self._limiter.hit([Tier("bot", str(row.id), self._rates.bot_per_minute, WINDOW)])
        if not bot_tier.allowed:
            raise ProblemError(429, "rate_limited", bot_tier.headers())

        settings: Mapping[str, Any] = row.settings if isinstance(row.settings, Mapping) else {}
        offered = [code for code in (row.languages or []) if code in ("tr", "en")] or ["tr"]
        lang = language if language in offered else offered[0]
        student_format = parse_student_format(row.student_number_format)
        # The guard reads the raw words once; everything after works on the masked text.
        verdict = input_guard.check(question)
        if verdict.error is not None:
            raise ProblemError(400, "invalid_request")
        input_guard.log_decision(verdict, student_format=student_format)
        masked = pii.mask(question, student_format=student_format)
        level: Literal["none", "medium", "high"] = "high" if verdict.high else "medium" if verdict.medium else "none"
        profile = BotProfile(
            institution_id=ctx.institution_id,
            bot_id=row.id,
            institution_name=row.institution_name,
            bot_name=row.name,
            contact_info=BotSettings.from_json(dict(settings)).contact_info,
            content_version=row.content_version,
            settings=settings,
            default_language=lang,  # type: ignore[arg-type]
            student_number_format=row.student_number_format,
        )
        ask = Ask(
            question_masked=masked.text,
            pii_found=masked.pii_found,
            guard=input_guard.allows,
            guard_level=level,
        )
        scope = QuotaScope(
            institution_id=str(ctx.institution_id),
            bot_id=str(row.id),
            institution_monthly=row.monthly_token_budget,
            bot_settings=settings,
        )
        trace = Trace()
        text, refused, reason, refusal, citations = "", False, None, None, []
        with metered(scope):
            async for event in orchestrator.answer(profile, ask, now=self._clock(), trace=trace):
                if isinstance(event, Delta):
                    text += event.text
                elif isinstance(event, Replace | Refused):
                    text, refused, reason = event.refusal.message, True, event.reason
                    refusal = refusal_out(event.refusal)
                    citations = []
                elif isinstance(event, Cached):
                    text, citations = event.text, list(event.citations)
                elif isinstance(event, Completed):
                    text = event.text
                    citations = [dataclasses.asdict(c) for c in event.citations]
                elif isinstance(event, Done):
                    trace = event.trace
        passages = await self._passages(ctx, row.id, trace)
        logger.info(
            "console_answered bot_id=%s pipeline=%s refusal=%s tokens_in=%d tokens_out=%d ms=%d",
            row.id, trace.pipeline_j, reason or "-", trace.tokens_in, trace.tokens_out, trace.total_ms,
        )
        return ConsoleAnswer(
            text=text,
            refused=refused,
            reason=reason,
            refusal=refusal,
            citations=citations,
            pii_masked=masked.pii_found,
            language=trace.language or lang,  # detected from the question; the choice is the fallback
            trace=trace,
            passages=passages,
        )

    async def _passages(self, ctx: TenantPrincipal, bot_id: uuid.UUID, trace: Trace) -> list[Passage]:
        """The retrieved passages in fusion order, named by document and ordinal, with their
        rerank scores. A passage gone since (or not of this bot) keeps its scores, unnamed."""
        retrieved = trace.retrieved[:MAX_TRACE_PASSAGES]
        reranked = {str(r.get("chunk_id")): r.get("score") for r in trace.rerank_scores}
        ids: list[uuid.UUID] = []
        for item in retrieved:
            try:
                ids.append(uuid.UUID(str(item.get("chunk_id"))))
            except ValueError:
                continue
        names: dict[str, tuple[str, str, int]] = {}
        if ids:
            async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
                rows = await s.execute(
                    select(Chunk.id, Chunk.ordinal, Document.public_id, Document.title)
                    .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
                    .join(Document, Document.id == DocumentVersion.document_id)
                    .where(bot_chunks(ctx.institution_id, bot_id), Chunk.id.in_(ids))
                )
                names = {str(r.id): (r.public_id, r.title, r.ordinal) for r in rows}
        out = []
        for item in retrieved:
            key = str(item.get("chunk_id"))
            doc, title, ordinal = names.get(key, (None, None, None))
            out.append(
                Passage(
                    document_id=doc,
                    document_title=title,
                    ordinal=ordinal,
                    score=_number(item.get("score")),
                    similarity=_number(item.get("similarity")),
                    rerank_score=_number(reranked.get(key)),
                )
            )
        return out


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None
