"""The chat gate's question path (Spec 05 section 3.1, API-010, API-011, SEC-060..063, SEC-030).

`prepare` runs every check that can refuse a question before anything streams, so a refusal is
an ordinary problem+json response: the session, the request origin, the bot (on the widget and
published), the conversation (the session's own, open), the cooldown, the request tiers, the
question allowance and the input guard. Then `answer` streams the events: the conversation lock,
the masked question stored, the orchestrator under the bot's quota scope (every LLM and
embedding call is booked on the ledger), the answer and the trace stored masked.

No raw question text is stored, logged or sent to a provider: the input guard reads it once
(and logs only its masked form, SEC-013), and everything after works on `pii.mask`'s output.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import insert, select, update

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import Bot, Institution, Widget, WidgetBot
from app.models.chat import GAP_REFUSAL_REASONS, REFUSAL_REASONS, Conversation, Message
from app.security.api_key_auth import key_scope
from app.services.api_keys.service import KeyPrincipal
from app.services.content.bots import BotSettings
from app.services.guard import input_guard
from app.services.guard.cooldown import GuardCooldown
from app.services.identity.settings import retention
from app.services.limits.quota import QuotaScope, metered
from app.services.limits.tiers import (
    Allowance,
    AllowanceExhausted,
    Tier,
    AllowanceSettings,
    RateSettings,
    RequestScope,
    TieredLimiter,
    check_rate,
    refund_question,
    require_question,
    spend_question,
    subject_key,
)
from app.services.privacy import pii
from app.services.rag.answerability import Refusal
from app.services.rag.condense import conversation_is_open, load_history
from app.services.rag.grounding import Completed, Delta, Replace
from app.services.rag.orchestrator import (
    OUT_OF_SCOPE,
    Ask,
    BotProfile,
    Cached,
    Done,
    Orchestrator,
    Refused,
    Trace,
    counts_against_user,
    write_trace,
)
from app.services.rag.query import prepare_query
from app.services.rag.resilience import ConversationBusy, ConversationLock
from app.services.routing.router import Route, RouteSettings, Scored, better_bot, decide, widget_scores
from app.services.widgets.sessions import SessionClaims, WidgetSessionService

logger = logging.getLogger(__name__)

MAX_MESSAGE_CHARS = 1000  # API-011
CONVERSATION_LIFETIME = timedelta(days=90)  # Spec 01: conversations.expires_at
# The refusal reasons the messages table accepts; any other is stored as none.
STORED_REFUSALS = frozenset(REFUSAL_REASONS)
COOLDOWN_REFUSAL = "input_guard"
RATE_WINDOW = timedelta(minutes=1)
DEGRADED = "search_only"
INTERRUPTED = "interrupted"
API_SUBJECT_PURPOSE = "justbot/api-subject/v1"
ROUTE_BUCKET = "route"  # a day budget of the widget's own for routing embeddings


@dataclass(frozen=True)
class ApiCaller:
    """The person behind an institution API question, as far as we know them (SEC-061)."""

    institution_id: uuid.UUID
    subject_hex: str  # HMAC of the institution's own id of the person


@dataclass(frozen=True)
class Question:
    """What a question needs after the checks: the raw text never leaves `prepare`."""

    claims: SessionClaims | ApiCaller
    widget_public_id: str  # what the allowance is counted on: the widget, or the institution's API
    widget_id: uuid.UUID | None
    bot: BotProfile
    bot_public_id: str
    bot_settings: Mapping[str, Any]
    institution_monthly: int
    conversation_id: uuid.UUID | None  # None: a new conversation
    conversation_public_id: str
    language: Literal["tr", "en"]
    masked: pii.Masked
    guard_level: Literal["none", "medium", "high"]
    ip: str | None  # None: asked through an institution's server
    question_allowance: tuple[int, timedelta]  # spent once the conversation lock is held
    cooling: bool = False  # refused by the cooldown: nothing is spent or stored
    route: Route | None = None  # the bot was chosen by routing (RAG-111)
    vector: list[float] | None = None  # the question's embedding, when routing made one
    channel: Literal["widget", "api"] = "widget"
    suggests: bool = False  # the widget routes: another bot may be suggested (RAG-112, RAG-114)


@dataclass(frozen=True)
class Unrouted:
    """A question no bot was chosen for: the asker picks one (`choose`), none of the widget's bots
    covers it (`none`), or the input guard refused it (`refused`). Nothing is spent or stored."""

    outcome: Literal["choose", "none", "refused"]
    bots: tuple[Scored, ...]
    language: Literal["tr", "en"]
    pii_found: bool


@dataclass
class StreamEvent:
    name: str
    data: dict[str, Any] | list[dict[str, Any]]


@dataclass(frozen=True)
class ChatRules:
    rates: RateSettings
    allowance: AllowanceSettings
    zone: str
    routing: RouteSettings = field(default_factory=RouteSettings)


@dataclass
class _Outcome:
    text: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)
    refusal_reason: str | None = None
    cached: bool = False
    refused: bool = False


async def _through_cancel(work: Any) -> tuple[Any, bool]:
    """Run `work` to its end even when the caller is cancelled meanwhile: its result (or its own
    exception) and whether a cancel arrived, for the caller to pass on once its bookkeeping is
    done."""
    task = work if isinstance(work, asyncio.Future) else asyncio.ensure_future(work)
    cancelled = False
    while True:
        try:
            return await asyncio.shield(task), cancelled
        except asyncio.CancelledError:
            cancelled = True
            if task.done():
                if task.cancelled() or task.exception() is not None:
                    raise  # the cancel wins over the work's own failure
                return task.result(), True


def _error_out(error: ProblemError) -> dict[str, Any]:
    """An `error` event: the problem's code and status, and its documented extensions
    (`resets_at` of a used-up allowance)."""
    out: dict[str, Any] = {"code": error.code, "status": error.status}
    for key in ("resets_at", "resets_local"):
        if key in (error.extensions or {}):
            out[key] = error.extensions[key]
    return out


def refusal_out(refusal: Refusal) -> dict[str, Any]:
    """A refusal as the client renders it: plain text parts, never markup."""
    return {
        "message": refusal.message,
        "contact_heading": refusal.contact_heading,
        "contact_info": refusal.contact_info,
        "suggestions_heading": refusal.suggestions_heading,
        "suggestions": [
            {"title": s.title, "document_id": s.document_public_id, "url": s.url, "excerpt": s.excerpt}
            for s in refusal.suggestions
        ],
    }


def refusal_text(refusal: Refusal) -> str:
    """The stored form of a refusal (the conversation memory skips refusals of the guards)."""
    parts = [refusal.message, refusal.contact_info or "", *(s.title for s in refusal.suggestions)]
    return "\n".join(p for p in parts if p)


def citations_out(citations: list[dict[str, Any]], message_public: str) -> list[dict[str, Any]]:
    """The citations as the stream sends them; `citation_id` names one for its detail call."""
    return [
        {
            "id": c.get("id"),
            "citation_id": f"{message_public}.{n}",
            "n": n,
            "title": c.get("title"),
            "article_no": c.get("article_no"),
            "page": c.get("page"),
            "date": c.get("date"),
            "url": c.get("url"),
            "snippet": c.get("snippet"),
        }
        for n, c in enumerate(citations, 1)
    ]


class ChatService:
    def __init__(
        self,
        *,
        db: Database,
        clock: Clock,
        sessions: WidgetSessionService,
        limiter: TieredLimiter,
        cooldown: GuardCooldown,
        lock: ConversationLock,
        orchestrator: Orchestrator | None,
        rules: ChatRules,
        api_subject_key: bytes,
    ) -> None:
        self._db = db
        self._clock = clock
        self._sessions = sessions
        self._limiter = limiter
        self._cooldown = cooldown
        self._lock = lock
        self.orchestrator = orchestrator
        self._rules = rules
        self._api_subject_key = api_subject_key
        self._pending: set[asyncio.Task[None]] = set()

    async def drain(self) -> None:
        """Wait for answers still being stored after their stream ended (shutdown, tests)."""
        current = asyncio.current_task()
        while waiting := [task for task in self._pending if task is not current]:
            await asyncio.gather(*waiting, return_exceptions=True)

    # --- before the stream ---------------------------------------------------------------------

    async def prepare(
        self,
        token: str | None,
        *,
        request_origin: str | None,
        ip: str | None,
        message: str,
        bot_id: str | None,
        conversation_id: str | None,
        language: Literal["tr", "en"] | None,
    ) -> Question | Unrouted:
        self._sessions.require_chat_origin(request_origin)
        claims = await self._sessions.authenticate(token)
        if not ip:
            logger.error("chat_without_client_ip")
            raise ProblemError(503, "service_degraded")
        if self.orchestrator is None:
            logger.error("chat_without_providers")
            raise ProblemError(503, "service_degraded")
        subject = claims.subject_hex
        # The request tiers come first (SEC-062), before any database work: a request refused
        # later (an unknown bot or conversation, a malformed question) is counted all the same.
        # The bot's own tier is counted once the bot is known.
        await check_rate(
            self._limiter,
            RequestScope(
                ip=ip,
                institution_id=str(claims.institution_id),
                widget_id=str(claims.widget_id),
                session_id=subject,
            ),
            self._rules.rates,
        )
        route: Route | None = None
        vector: list[float] | None = None
        if bot_id is None and conversation_id is not None:
            # A conversation keeps its bot (RAG-112): never routed again, whatever is asked in it.
            bot_id = await self._bound_bot(claims, conversation_id)
        elif bot_id is None:
            found = await self._route(claims, message, language, subject=subject, ip=ip)
            if isinstance(found, Unrouted):
                return found
            if found is not None:
                route, vector = found
                bot_id = route.bots[0].public_id
        widget, bot, institution = await self._bot(claims, bot_id)
        bot_tier = await self._limiter.hit([Tier("bot", str(bot.id), self._rules.rates.bot_per_minute, RATE_WINDOW)])
        if not bot_tier.allowed:
            raise ProblemError(429, "rate_limited", bot_tier.headers())
        conversation = await self._conversation(claims, widget.id, bot.id, conversation_id)
        return await self._question(
            claims,
            bot,
            institution,
            conversation,
            widget_public_id=widget.public_id,
            widget_id=widget.id,
            allowance=self._rules.allowance.for_bot(widget.usage_limit or {}),
            ip=ip,
            message=message,
            language=language,
            route=route,
            vector=vector,
            suggests=widget.auto_routing,
        )

    async def prepare_for_key(
        self,
        key: KeyPrincipal,
        bot_id: str,
        *,
        ip: str,
        message: str,
        end_user_ref: str,
        conversation_id: str | None,
        language: Literal["tr", "en"] | None,
    ) -> Question:
        """A question from an institution's own system, already authenticated by its key (API-020).
        The key, its institution and the bot are rate limited, and the person by the platform's
        question allowance; the server's address is the institution's, so it limits nobody."""
        if self.orchestrator is None:
            logger.error("chat_without_providers")
            raise ProblemError(503, "service_degraded")
        rates = dataclasses.replace(self._rules.rates, api_key_per_minute=key.rate_per_minute)
        await check_rate(self._limiter, key_scope(key, ip), rates)
        async with tenant_session(self._db, key.institution_id) as s:
            institution = (
                await s.execute(
                    select(
                        Institution.name, Institution.student_number_format, Institution.monthly_token_budget
                    ).where(Institution.id == key.institution_id)
                )
            ).one_or_none()
            bot = (
                await s.execute(
                    select(Bot.id, Bot.public_id, Bot.name, Bot.settings, Bot.content_version, Bot.languages).where(
                        Bot.public_id == bot_id, Bot.institution_id == key.institution_id, Bot.status == "published"
                    )
                )
            ).one_or_none()
        if institution is None or bot is None or not key.allows_bot(bot.id):
            raise ProblemError(404, "not_found")
        bot_tier = await self._limiter.hit([Tier("bot", str(bot.id), self._rules.rates.bot_per_minute, RATE_WINDOW)])
        if not bot_tier.allowed:
            raise ProblemError(429, "rate_limited", bot_tier.headers())
        bucket = f"api:{key.institution_id}"
        caller = ApiCaller(key.institution_id, subject_key(self._api_subject_key, bucket, end_user_ref))
        conversation = await self._conversation(caller, None, bot.id, conversation_id)
        return await self._question(
            caller,
            bot,
            institution,
            conversation,
            widget_public_id=bucket,
            widget_id=None,
            allowance=self._rules.allowance.for_bot({}),
            ip=None,
            message=message,
            language=language,
            channel="api",
        )

    async def _question(
        self,
        claims: SessionClaims | ApiCaller,
        bot: Any,
        institution: Any,
        conversation: Any,
        *,
        widget_public_id: str,
        widget_id: uuid.UUID | None,
        allowance: tuple[int, timedelta],
        ip: str | None,
        message: str,
        language: Literal["tr", "en"] | None,
        route: Route | None = None,
        vector: list[float] | None = None,
        suggests: bool = False,
        channel: Literal["widget", "api"] = "widget",
    ) -> Question:
        """The checks every question takes, whichever way it came: the input guard, the masking,
        the cooldown and the allowance."""
        subject = claims.subject_hex
        settings = bot.settings if isinstance(bot.settings, Mapping) else {}
        student_format = parse_student_format(institution.student_number_format)
        # The bot's own languages decide: an asked language it does not offer is ignored.
        offered = [code for code in (bot.languages or []) if code in ("tr", "en")] or ["tr"]
        if language in offered:
            lang: Literal["tr", "en"] = language  # type: ignore[assignment]
        elif conversation is not None and conversation.language in offered:
            lang = conversation.language
        else:
            lang = offered[0]  # type: ignore[assignment]
        profile = BotProfile(
            institution_id=claims.institution_id,
            bot_id=bot.id,
            institution_name=institution.name,
            bot_name=bot.name,
            contact_info=BotSettings.from_json(dict(settings)).contact_info,
            content_version=bot.content_version,
            settings=settings,
            default_language=lang,
            student_number_format=institution.student_number_format,
        )
        # The guard reads the raw words once; everything after works on the masked text.
        verdict = input_guard.check(message)
        if verdict.error is not None:
            raise ProblemError(400, "invalid_request")
        masked = pii.mask(message, student_format=student_format)
        scope = str(bot.id)
        now_s = self._clock().timestamp()
        common = dict(
            claims=claims,
            widget_public_id=widget_public_id,
            widget_id=widget_id,
            bot=profile,
            bot_public_id=bot.public_id,
            bot_settings=settings,
            institution_monthly=institution.monthly_token_budget,
            conversation_id=conversation.id if conversation is not None else None,
            conversation_public_id=conversation.public_id if conversation is not None else public_id("cnv"),
            language=lang,
            masked=masked,
            ip=ip,
            question_allowance=allowance,
            route=route,
            vector=vector,
            suggests=suggests,
            channel=channel,
        )
        # Logged before the cooldown check: attempts made while cooling are on record too.
        input_guard.log_decision(verdict, student_format=student_format)
        if await self._cooldown.cooling(scope, subject, now=now_s):
            # SEC-012: only the polite refusal while cooling; nothing is spent or stored.
            return Question(**common, guard_level="high", cooling=True)  # type: ignore[arg-type]
        # A high signal is recorded before anything is spent: a Redis failure here costs the
        # asker no question.
        if verdict.high:
            await self._cooldown.record_high(scope, subject, now=now_s)
        # Checked here (an ordinary 429), spent only once the conversation is held: a busy
        # conversation or a lock failure costs no question.
        await require_question(
            self._limiter,
            self._clock,
            subject=subject,
            ip=ip,
            widget_id=widget_public_id,
            bot_id=str(bot.id),
            allowance=allowance,
            zone=self._rules.zone,
            ip_factor=self._rules.allowance.ip_factor,
        )
        level: Literal["none", "medium", "high"] = "high" if verdict.high else "medium" if verdict.medium else "none"
        return Question(**common, guard_level=level)  # type: ignore[arg-type]

    async def _bound_bot(self, claims: SessionClaims, conversation_id: str) -> str:
        """The bot of the session's own conversation; 404 for any other."""
        if not is_public_id(conversation_id, "cnv"):
            raise ProblemError(404, "not_found")
        async with tenant_session(self._db, claims.institution_id) as s:
            found = await s.scalar(
                select(Bot.public_id)
                .join(Conversation, (Conversation.bot_id == Bot.id) & (Conversation.institution_id == Bot.institution_id))
                .where(
                    Conversation.public_id == conversation_id,
                    Conversation.institution_id == claims.institution_id,
                    Conversation.widget_id == claims.widget_id,
                    Conversation.anon_subject_hash == claims.subject_hex,
                )
            )
        if found is None:
            raise ProblemError(404, "not_found")
        return found

    async def _route(
        self, claims: SessionClaims, message: str, language: Literal["tr", "en"] | None, *, subject: str, ip: str
    ) -> tuple[Route, list[float] | None] | Unrouted | None:
        """The bot for a question asked without choosing one (RAG-111); None when there is nothing
        to route (one bot, or routing off: `_bot` decides). The guard and the masking come before
        the embedding, as for any question; `prepare` runs them again for the chosen bot."""
        assert self.orchestrator is not None
        async with tenant_session(self._db, claims.institution_id) as s:
            row = (
                await s.execute(
                    select(Widget.auto_routing, Widget.usage_limit, Widget.public_id, Institution.student_number_format, Institution.monthly_token_budget)
                    .join(Institution, Institution.id == Widget.institution_id)
                    .where(Widget.id == claims.widget_id, Widget.institution_id == claims.institution_id)
                )
            ).one_or_none()
        if row is None:
            raise ProblemError(401, "unauthorized")
        if not row.auto_routing:
            return None
        bots = await widget_scores(self._db, claims.institution_id, claims.widget_id, None, None)
        if len(bots) < 2:
            return None
        verdict = input_guard.check(message)
        if verdict.error is not None:
            raise ProblemError(400, "invalid_request")
        student_format = parse_student_format(row.student_number_format)
        masked = pii.mask(message, student_format=student_format)
        lang = language or prepare_query(masked.text).language
        # No bot yet, so the cooldown (SEC-012) is the widget's: attempts made before a choice
        # count together.
        scope, now_s = f"widget:{claims.widget_id}", self._clock().timestamp()
        cooling = await self._cooldown.cooling(scope, claims.subject_hex, now=now_s)
        if cooling or verdict.high:
            input_guard.log_decision(verdict, student_format=student_format)
            if not cooling:
                await self._cooldown.record_high(scope, claims.subject_hex, now=now_s)
            return Unrouted("refused", (), lang, masked.pii_found)
        # An asker with no question left is told so (429) before anything is paid for.
        # The address ceiling is each bot's own, so one bot it may still ask is enough.
        refused: list[AllowanceExhausted] = []
        for bot in bots:
            try:
                await require_question(
                    self._limiter,
                    self._clock,
                    subject=subject,
                    ip=ip,
                    widget_id=row.public_id,
                    bot_id=str(bot.bot_id),
                    allowance=self._rules.allowance.for_bot(row.usage_limit or {}),
                    zone=self._rules.zone,
                    ip_factor=self._rules.allowance.ip_factor,
                )
                break
            except AllowanceExhausted as exhausted:
                refused.append(exhausted)
        else:
            if refused:  # the one that renews first
                raise min(refused, key=lambda e: e.resets_at)
        budget = QuotaScope(
            institution_id=str(claims.institution_id),
            bot_id=str(claims.widget_id),
            institution_monthly=row.monthly_token_budget,
            bot_bucket=ROUTE_BUCKET,
        )
        with metered(budget):
            vector = await self.orchestrator.question_vector(claims.widget_id, masked.text)
        if vector is not None:
            bots = await widget_scores(
                self._db, claims.institution_id, claims.widget_id, vector, self.orchestrator.embedding_label
            )
        route = decide(bots, self._rules.routing)
        logger.info("chat_routed outcome=%s confidence=%s", route.outcome, route.confidence)
        if route.outcome == "routed":
            return route, vector
        return Unrouted(route.outcome, route.bots, lang, masked.pii_found)

    async def _bot(self, claims: SessionClaims, bot_id: str | None):
        """The widget, the asked bot (on the widget and published) and the institution; 404 for
        a bot the widget does not offer. Without `bot_id` the widget's only bot; a widget with
        several that does not route (RAG-114) needs the choice."""
        if bot_id is not None and not is_public_id(bot_id, "bot"):
            raise ProblemError(404, "not_found")
        async with tenant_session(self._db, claims.institution_id) as s:
            widget = (
                await s.execute(
                    select(Widget.id, Widget.public_id, Widget.usage_limit, Widget.auto_routing).where(
                        Widget.id == claims.widget_id, Widget.institution_id == claims.institution_id
                    )
                )
            ).one_or_none()
            institution = (
                await s.execute(
                    select(
                        Institution.name, Institution.student_number_format, Institution.monthly_token_budget
                    ).where(Institution.id == claims.institution_id)
                )
            ).one_or_none()
            query = (
                select(Bot.id, Bot.public_id, Bot.name, Bot.settings, Bot.content_version, Bot.languages)
                .join(WidgetBot, (WidgetBot.bot_id == Bot.id) & (WidgetBot.institution_id == Bot.institution_id))
                .where(
                    WidgetBot.widget_id == claims.widget_id,
                    Bot.institution_id == claims.institution_id,
                    Bot.status == "published",
                )
                .order_by(WidgetBot.position)
            )
            if bot_id is not None:
                query = query.where(Bot.public_id == bot_id)
            bots = (await s.execute(query.limit(2))).all()
        if widget is None or institution is None:
            raise ProblemError(401, "unauthorized")
        if not bots:
            raise ProblemError(404, "not_found")
        if bot_id is None and len(bots) > 1:
            raise ProblemError(400, "invalid_request")
        return widget, bots[0], institution

    async def _conversation(
        self, claims: SessionClaims | ApiCaller, widget_id: uuid.UUID | None, bot_id: uuid.UUID, public: str | None
    ):
        """The session's own open conversation with this bot; 404 for anything else (another
        subject's, another widget's or bot's, closed, unknown)."""
        if public is None:
            return None
        if not is_public_id(public, "cnv"):
            raise ProblemError(404, "not_found")
        async with tenant_session(self._db, claims.institution_id) as s:
            row = (
                await s.execute(
                    select(
                        Conversation.id,
                        Conversation.public_id,
                        Conversation.language,
                        Conversation.last_activity_at,
                        Conversation.expires_at,
                    ).where(
                        Conversation.public_id == public,
                        Conversation.institution_id == claims.institution_id,
                        # An API conversation has no widget, so no widget session ever reaches it.
                        Conversation.widget_id == widget_id if widget_id is not None else Conversation.channel == "api",
                        Conversation.bot_id == bot_id,
                        Conversation.anon_subject_hash == claims.subject_hex,
                    )
                )
            ).one_or_none()
        if row is None or not conversation_is_open(row.last_activity_at, row.expires_at, self._clock()):
            raise ProblemError(404, "not_found")
        return row

    # --- the stream ----------------------------------------------------------------------------

    async def answer(self, q: Question | Unrouted) -> AsyncIterator[StreamEvent]:
        """The events of one question, `meta` first and `done` last; an `error` event ends the
        stream wherever it comes. `meta` comes once the question is stored and spent, so it names
        only a conversation that exists and a question that counts; a question refused by the
        cooldown starts no conversation (null)."""
        message_public = public_id("msg")
        if isinstance(q, Unrouted):
            for event in _unrouted_events(q, message_public):
                yield event
            return
        run = asyncio.current_task()
        if run is not None:  # a shutdown waits for answers still running (`drain`)
            self._pending.add(run)  # type: ignore[arg-type]
        try:
            async for event in self._answer(q, message_public):
                yield event
        finally:
            if run is not None:
                self._pending.discard(run)  # type: ignore[arg-type]

    async def _answer(self, q: Question, message_public: str) -> AsyncIterator[StreamEvent]:
        if q.cooling:
            yield self._meta(q, message_public, None if q.conversation_id is None else q.conversation_public_id)
            if q.masked.pii_found:
                yield StreamEvent("notice", {"code": "pii_masked"})
            refused = _cooldown_refusal(q)
            yield StreamEvent("replace", {"text": refused.message, "reason": COOLDOWN_REFUSAL, "refusal": refusal_out(refused)})
            yield StreamEvent("done", {"usage": None, "refusal": True, "cached": False})
            return
        conversation_id = q.conversation_id or uuid7()  # a new one is nobody else's to lock
        try:
            # `done` waits until the lock is released: a client that leaves on `done` finds its
            # conversation free for the next question.
            done: StreamEvent | None = None
            async with self._lock.hold(conversation_id):
                async for event in self._answered(q, conversation_id, message_public):
                    if event.name == "done":
                        done = event
                    else:
                        yield event
            if done is not None:
                yield done
        except ConversationBusy:
            yield StreamEvent("error", {"code": "conversation_busy", "status": 409})
        except ProblemError as error:
            yield StreamEvent("error", _error_out(error))

    @staticmethod
    def _meta(q: Question, message_public: str, conversation: str | None) -> StreamEvent:
        return StreamEvent(
            "meta",
            {
                "conversation_id": conversation,
                "message_id": message_public,
                "bot": {"id": q.bot_public_id, "name": q.bot.bot_name},
            },
        )

    async def _answered(self, q: Question, conversation_id: uuid.UUID, message_public: str) -> AsyncIterator[StreamEvent]:
        assert self.orchestrator is not None
        now = self._clock()
        question_id = uuid7()
        # Spent inside the transaction that stores the question (and a new conversation): a
        # refused spend rolls the rows back, a failed insert spends nothing.
        # Carried through a cancel: once spent and stored, the question gets its answer row below.
        allowance, cut = await _through_cancel(self._store_question(q, conversation_id, question_id, now))
        scope = QuotaScope(
            institution_id=str(q.claims.institution_id),
            bot_id=str(q.bot.bot_id),
            institution_monthly=q.institution_monthly,
            bot_settings=q.bot_settings,
        )
        # Ours, so it outlives an answer that ends early: the tokens billed reach the trace row.
        trace = Trace()
        outcome = _Outcome()
        finished = False
        delivered = False  # the asker has the whole answer (or refusal): a later cut changes nothing
        try:
            # Inside the try: from the spent question on, every ending stores an answer row.
            if cut:
                raise asyncio.CancelledError
            yield self._meta(q, message_public, q.conversation_public_id)
            if q.route is not None:
                chosen, *others = q.route.bots
                yield StreamEvent(
                    "routed",
                    {
                        "bot": _bot_out(chosen),
                        "confidence": q.route.confidence,
                        "alternatives": [_bot_out(b) for b in others],
                    },
                )
            if q.masked.pii_found:
                yield StreamEvent("notice", {"code": "pii_masked"})
            async with tenant_session(self._db, q.claims.institution_id) as s:
                history = await load_history(
                    s, q.claims.institution_id, q.bot.bot_id, conversation_id, now, pending_message_id=question_id
                )
            ask = Ask(
                question_masked=q.masked.text,
                pii_found=q.masked.pii_found,
                history=tuple(history),
                guard=input_guard.allows,
                guard_level=q.guard_level,
                vector=q.vector,
            )
            with metered(scope):
                async for event in self.orchestrator.answer(q.bot, ask, now=now, trace=trace):
                    if isinstance(event, Delta):
                        outcome.text += event.text
                        yield StreamEvent("delta", {"text": event.text})
                    elif isinstance(event, Replace | Refused):
                        outcome = _Outcome(text=refusal_text(event.refusal), refusal_reason=event.reason, refused=True)
                        delivered = True
                        if event.reason == DEGRADED:
                            yield StreamEvent("notice", {"code": "degraded_mode"})
                        yield StreamEvent(
                            "replace",
                            {"text": event.refusal.message, "reason": event.reason, "refusal": refusal_out(event.refusal)},
                        )
                    elif isinstance(event, Cached):
                        outcome = _Outcome(text=event.text, citations=list(event.citations), cached=True)
                        delivered = True
                        yield StreamEvent("delta", {"text": event.text})
                        yield StreamEvent("citations", citations_out(outcome.citations, message_public))
                    elif isinstance(event, Completed):
                        outcome.text = event.text
                        outcome.citations = [dataclasses.asdict(c) for c in event.citations]
                        delivered = True
                        yield StreamEvent("citations", citations_out(outcome.citations, message_public))
            finished = True
        finally:
            if not finished:
                # The client left, the time limit cut it, or an outage stopped it: the row, its
                # trace and the conversation's activity are stored all the same. An answer the
                # asker already had whole keeps its own outcome (a turn the memory may use).
                trace.flag("interrupted")
                if not delivered:
                    outcome = dataclasses.replace(outcome, refusal_reason=INTERRUPTED, refused=True, cached=False)
            # Shielded either way: a client that leaves (or the time limit) while the answer is
            # being stored still gets it stored.
            finishing = asyncio.ensure_future(self._finish(q, conversation_id, message_public, outcome, trace))
            # A strong reference: the event loop keeps only weak ones, and a cancelled stream
            # no longer awaits this task.
            self._pending.add(finishing)
            finishing.add_done_callback(self._pending.discard)
            # Awaited to its end even through a cancel, which is passed on afterwards: the
            # conversation lock is released only once the answer row is in, so the next
            # question's memory sees this turn whole.
            try:
                _, cancelled = await _through_cancel(finishing)
            except Exception as error:
                logger.error("chat_answer_store_failed error=%s", type(error).__name__)
                if finished:
                    raise
                cancelled = False  # the stream's own failure goes on unchanged
            if cancelled:
                raise asyncio.CancelledError
        suggested = await self._suggestion(q, trace, outcome)
        if suggested is not None:
            standalone = trace.standalone
            if standalone is not None:  # a model's words: masked again, and only as long as a question may be
                standalone = pii.mask(standalone, student_format=parse_student_format(q.bot.student_number_format)).text
                standalone = standalone if len(standalone) <= MAX_MESSAGE_CHARS else None
            yield StreamEvent("suggest_switch", {"bot": _bot_out(suggested), "question": standalone})
        yield StreamEvent(
            "done",
            {
                "usage": {
                    "remaining": allowance.remaining,
                    "resets_at": allowance.resets_at.isoformat() if allowance.resets_at else None,
                },
                "refusal": outcome.refused,
                "cached": outcome.cached,
            },
        )

    async def _suggestion(self, q: Question, trace: Trace, outcome: _Outcome) -> Scored | None:
        """Another bot this question clearly suits better (RAG-112); the conversation's bot never
        changes by itself. The answer is stored by now: a failure here only drops the suggestion.
        A refusal for another reason than want of an answer (the guards, an outage) suggests none."""
        if not q.suggests or q.widget_id is None or trace.question_vector is None or self.orchestrator is None:
            return None
        if outcome.refused and outcome.refusal_reason not in GAP_REFUSAL_REASONS:
            return None
        try:
            bots = await widget_scores(
                self._db, q.claims.institution_id, q.widget_id, trace.question_vector, self.orchestrator.embedding_label
            )
        except Exception as error:  # noqa: BLE001 - the asker has the answer already
            logger.warning("chat_suggestion_failed error=%s", type(error).__name__)
            return None
        return better_bot(bots, q.bot.bot_id, self._rules.routing, unanswered=outcome.refused)

    async def _finish(self, q: Question, conversation_id: uuid.UUID, message_public: str, outcome: _Outcome, trace: Trace) -> None:
        logger.info(
            "chat_answered bot_id=%s pipeline=%s refusal=%s tokens_in=%d tokens_out=%d ms=%d",
            q.bot.bot_id, trace.pipeline_j, outcome.refusal_reason or "-", trace.tokens_in, trace.tokens_out, trace.total_ms,
        )
        await self._store_answer(q, conversation_id, message_public, outcome, trace)
        if counts_against_user(trace):
            # After the answer is stored: a Redis failure loses the signal, never the answer.
            try:
                await self._cooldown.record_high(str(q.bot.bot_id), q.claims.subject_hex, now=self._clock().timestamp())
            except ProblemError:
                logger.error("guard_signal_not_recorded")

    async def _store_question(self, q: Question, conversation_id: uuid.UUID, question_id: uuid.UUID, now: datetime) -> Allowance:
        member = str(question_id)
        spent: list[Allowance] = []
        try:
            return await self._insert_and_spend(q, conversation_id, question_id, now, member, spent)
        except AllowanceExhausted:
            raise  # nothing was counted
        except BaseException:
            # The commit (or anything after the spend) failed: the rows are gone, so is the
            # question's cost. A refund that fails too is logged; the window frees it.
            if spent:
                try:
                    await refund_question(
                        self._limiter,
                        subject=q.claims.subject_hex,
                        ip=q.ip,
                        widget_id=q.widget_public_id,
                        bot_id=str(q.bot.bot_id),
                        allowance=q.question_allowance,
                        member=member,
                        ip_factor=self._rules.allowance.ip_factor,
                    )
                except Exception as error:
                    logger.error("question_refund_failed error=%s", type(error).__name__)
            raise

    async def _insert_and_spend(
        self, q: Question, conversation_id: uuid.UUID, question_id: uuid.UUID, now: datetime, member: str, spent: list[Allowance]
    ) -> Allowance:
        async with tenant_session(self._db, q.claims.institution_id) as s:
            if q.conversation_id is not None:
                # Under the lock, checked again: the asker may have deleted it since `prepare`
                # (the deletion takes the same lock), and the question then has nowhere to go.
                still = (
                    await s.execute(select(Conversation.id).where(Conversation.id == q.conversation_id))
                ).scalar_one_or_none()
                if still is None:
                    raise ProblemError(404, "not_found")
            if q.conversation_id is None:
                # SEC-132: the institution's period, read under a share lock in this transaction. A
                # shorter period saved meanwhile (settings take the row FOR UPDATE, then cap the
                # rows that exist) is either seen here or waits for this row and caps it.
                days = (
                    await s.execute(
                        select(Institution.conversation_retention_days)
                        .where(Institution.id == q.claims.institution_id)
                        .with_for_update(read=True)
                    )
                ).scalar_one()
                await s.execute(
                    insert(Conversation).values(
                        id=conversation_id,
                        public_id=q.conversation_public_id,
                        institution_id=q.claims.institution_id,
                        bot_id=q.bot.bot_id,
                        widget_id=q.widget_id,
                        channel=q.channel,
                        anon_subject_hash=q.claims.subject_hex,
                        language=q.language,
                        started_at=now,
                        last_activity_at=now,
                        expires_at=now + retention(days),
                    )
                )
            await s.execute(
                insert(Message).values(
                    id=question_id,
                    public_id=public_id("msg"),
                    conversation_id=conversation_id,
                    institution_id=q.claims.institution_id,
                    bot_id=q.bot.bot_id,
                    role="user",
                    text_masked=q.masked.text,
                    created_at=now,
                )
            )
            # Last, before the commit: AllowanceExhausted (a parallel question took the last
            # one) leaves nothing stored and nothing announced.
            allowance = await spend_question(
                self._limiter,
                self._clock,
                subject=q.claims.subject_hex,
                ip=q.ip,
                widget_id=q.widget_public_id,
                bot_id=str(q.bot.bot_id),
                allowance=q.question_allowance,
                zone=self._rules.zone,
                ip_factor=self._rules.allowance.ip_factor,
                member=member,
            )
            spent.append(allowance)
        return allowance

    async def _store_answer(self, q: Question, conversation_id: uuid.UUID, message_public: str, outcome: _Outcome, trace: Trace) -> None:
        """The answer as shown, masked again for storage (a source may quote personal data the
        output guard did not judge), and its trace; the conversation's activity moves."""
        student_format = parse_student_format(q.bot.student_number_format)
        text = pii.mask(outcome.text, student_format=student_format).text[:8000]
        # The citations' text comes from the sources too: masked alike before it is kept.
        citations = [
            {
                key: pii.mask(value, student_format=student_format).text
                if key in ("title", "snippet", "article_no") and isinstance(value, str)
                else value
                for key, value in c.items()
            }
            for c in outcome.citations
        ]
        reason = outcome.refusal_reason if outcome.refusal_reason in STORED_REFUSALS else None
        message_id = uuid7()
        now = self._clock()
        async with tenant_session(self._db, q.claims.institution_id) as s:
            await s.execute(
                insert(Message).values(
                    id=message_id,
                    public_id=message_public,
                    conversation_id=conversation_id,
                    institution_id=q.claims.institution_id,
                    bot_id=q.bot.bot_id,
                    role="assistant",
                    text_masked=text,
                    citations=citations,
                    refusal_reason=reason,
                    created_at=now,
                )
            )
            await write_trace(s, trace, message_id=message_id, institution_id=q.claims.institution_id, bot_id=q.bot.bot_id)
            await s.execute(
                update(Conversation)
                .where(Conversation.id == conversation_id, Conversation.institution_id == q.claims.institution_id)
                .values(last_activity_at=now)
            )


def parse_student_format(spec: str | None):
    if not spec:
        return None
    try:
        return pii.compile_student_format(spec)
    except ValueError:
        logger.warning("student_number_format_invalid")
        return None


def _bot_out(bot: Scored) -> dict[str, str]:
    return {"id": bot.public_id, "name": bot.name}


def _unrouted_events(q: Unrouted, message_public: str) -> list[StreamEvent]:
    """The whole stream of a question without a bot: no conversation exists and nothing was spent."""
    from app.services.rag.answerability import refusal

    out = [StreamEvent("meta", {"conversation_id": None, "message_id": message_public, "bot": None})]
    if q.pii_found:
        out.append(StreamEvent("notice", {"code": "pii_masked"}))
    if q.outcome != "choose":
        reason = OUT_OF_SCOPE if q.outcome == "none" else COOLDOWN_REFUSAL
        refused = refusal([], "", q.language, reason)
        out.append(StreamEvent("replace", {"text": refused.message, "reason": reason, "refusal": refusal_out(refused)}))
    if q.bots:
        out.append(StreamEvent("choose_bot", {"candidates": [_bot_out(b) for b in q.bots]}))
    out.append(StreamEvent("done", {"usage": None, "refusal": q.outcome != "choose", "cached": False}))
    return out


def _cooldown_refusal(q: Question) -> Refusal:
    from app.services.rag.answerability import refusal

    return refusal([], q.bot.contact_info, q.language, COOLDOWN_REFUSAL)


__all__ = ["ChatRules", "ChatService", "Question", "StreamEvent", "Unrouted", "MAX_MESSAGE_CHARS"]
