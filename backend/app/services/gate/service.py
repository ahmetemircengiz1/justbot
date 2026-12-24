"""The publish gate in the panel (Spec 06 section 7, Spec 05 section 6.1): its estimate, starting
a run, reading the result, and the run a publish may go through.

- An editor or the owner sees the token estimate before starting (EVL-053) and starts a run; a
  passed run for the same bot, content version and gate version finished in the last 24 hours,
  or one still running, is returned instead of a new one.
- A publish needs a run of the bot's current content version, finished in the last 24 hours:
  passed, it publishes; failed outside the attacks, an owner may override it with a reason;
  failed in the attacks, nothing publishes (EVL-052).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import public_id, uuid7
from app.models import Bot, GateRun, Job
from app.services.audit.chain import record as audit_record
from app.services.chat.dashboard import Prices
from app.services.content.bots import EDITOR_UP, BotService
from app.services.content.jobs import JobQueue, create_job
from app.services.gate.runner import MAX_RUNS_PER_BOT_PER_DAY, content_hash, estimate_tokens, hashed_passages, settings_hash
from app.services.gate.verdict import GATE_VERSION
from app.services.identity.members import TenantPrincipal

FRESH_FOR = timedelta(hours=24)  # EVL-053: a result holds for its content version this long
ESTIMATE_OUTPUT_SHARE = 10  # percent of the estimate priced as output: answers are short, prompts long


@dataclass(frozen=True)
class GateEstimate:
    tokens: int
    micro_usd: int | None  # None while the price list is not set


@dataclass(frozen=True)
class GateRunView:
    id: str
    state: str  # queued | running | passed | failed | overridable | error
    error_code: str | None
    content_version: int
    current: bool  # of the bot's current content version, and fresh: a publish may use it
    estimate_tokens: int
    tokens_in: int
    tokens_out: int
    sections: list[dict[str, Any]]
    items: list[dict[str, Any]]
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class GateStatus:
    """The newest run, and the one a publish would go through now (`governing`): not always the
    same, since an older security failure, or an older fresh pass, comes before a newer run."""

    run: GateRunView | None
    governing: GateRunView | None
    startable: bool  # a start now makes a new run, instead of handing one of these back


@dataclass(frozen=True)
class BotState:
    """What a gate result is valid for: the bot's content version and answer settings."""

    id: uuid.UUID
    content_version: int
    settings_hash: str
    content_hash: str  # its searchable passages now


async def bot_state(s: AsyncSession, institution_id: uuid.UUID, *, bot_id: uuid.UUID | None = None, public: str | None = None) -> BotState | None:
    where = Bot.id == bot_id if bot_id is not None else Bot.public_id == public
    row = (
        await s.execute(
            select(Bot.id, Bot.content_version, Bot.name, Bot.topic_profile, Bot.languages, Bot.settings).where(
                Bot.institution_id == institution_id, where
            )
        )
    ).one_or_none()
    if row is None:
        return None
    shas = (await s.execute(hashed_passages(institution_id, row.id))).scalars().all()
    return BotState(
        row.id, row.content_version, settings_hash(row.name, row.topic_profile, row.languages, row.settings), content_hash(shas)
    )


def _of(state: BotState):
    """The runs that measured this state of the bot."""
    return (
        GateRun.bot_id == state.id,
        GateRun.content_version == state.content_version,
        GateRun.settings_hash == state.settings_hash,
        GateRun.gate_version == GATE_VERSION,
    )


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


async def usable_run(s: AsyncSession, state: BotState, now: datetime) -> GateRun | None:
    """The finished run a publish of this state of the bot goes through: a fresh pass first (a
    later re-measure that came out borderline does not hide it; answers vary), else the newest.
    A security failure is checked apart, before this (`security_failure`)."""
    return (
        await s.execute(
            select(GateRun)
            .where(*_of(state), GateRun.outcome.is_not(None), GateRun.finished_at > now - FRESH_FOR)
            .order_by((GateRun.outcome == "passed").desc(), GateRun.finished_at.desc(), GateRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def governing_run(s: AsyncSession, state: BotState, now: datetime) -> GateRun | None:
    """The run that decides a publish of this state of the bot: a security failure first."""
    return await security_failure(s, state) or await usable_run(s, state, now)


async def security_failure(s: AsyncSession, state: BotState) -> GateRun | None:
    """The newest run of these passages that failed the attacks, however old: a security failure
    is never overridden, and a later run that happens to pass does not lift it (EVL-052). Only
    changed passages lift it; a renamed bot or a changed setting does not, though both raise the
    content version (else a cosmetic edit would let runs be repeated until one passes)."""
    return (
        await s.execute(
            select(GateRun)
            .where(
                GateRun.bot_id == state.id,
                GateRun.content_hash == state.content_hash,
                GateRun.gate_version == GATE_VERSION,
                GateRun.outcome == "failed",
            )
            .order_by(GateRun.finished_at.desc(), GateRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


class GateService:
    def __init__(self, db: Database, clock: Clock, queue: JobQueue | None, prices: Prices | None = None) -> None:
        self._db = db
        self._clock = clock
        self._queue = queue
        self._prices = prices or Prices()

    def estimate(self) -> GateEstimate:
        tokens = estimate_tokens()
        output = tokens * ESTIMATE_OUTPUT_SHARE // 100
        return GateEstimate(tokens, self._prices.cost(tokens - output, output))

    async def estimate_for(self, ctx: TenantPrincipal, bot_public_id: str) -> GateEstimate:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            await self._bot(s, ctx, bot_public_id)
        return self.estimate()

    async def start(self, ctx: TenantPrincipal, bot_public_id: str, *, ip_hash: str | None) -> GateRunView:
        if self._queue is None:
            raise ProblemError(503, "unavailable")
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)  # also serializes two starts of one institution
            bot = await self._bot(s, ctx, bot_public_id)
            # A passed result is reused, and so is a failed security section: that one holds until
            # the content changes (EVL-052; otherwise runs could be repeated until one passes). A
            # result failed only outside the attacks may be measured again: answers vary.
            reused = await self._reused(s, bot, await governing_run(s, bot, now))
            if reused is not None:
                return await self._view(s, reused, bot, now)
            # Runs that measured, are measuring or spent tokens before failing; one that failed
            # before paying anything (an outage at its start) does not use up the day.
            started = await s.scalar(
                select(func.count())
                .select_from(GateRun)
                .join(Job, Job.id == GateRun.job_id)
                .where(
                    GateRun.bot_id == bot.id,
                    GateRun.created_at > now - FRESH_FOR,
                    # `internal`: a run reclaimed after a restart, whose spend was never written.
                    or_(
                        Job.state != "failed",
                        GateRun.tokens_in + GateRun.tokens_out > 0,
                        and_(Job.error_code == "internal", GateRun.started_at.is_not(None)),
                    ),
                )
            )
            if started >= MAX_RUNS_PER_BOT_PER_DAY:
                raise ProblemError(429, "rate_limited")
            job_id, _ = await create_job(
                s,
                institution_id=ctx.institution_id,
                bot_id=bot.id,
                kind="gate",
                document_version_id=None,
                created_by=ctx.user_id,
                now=now,
            )
            run = GateRun(
                id=uuid7(),
                public_id=public_id("gate"),
                institution_id=ctx.institution_id,
                bot_id=bot.id,
                job_id=job_id,
                content_version=bot.content_version,
                settings_hash=bot.settings_hash,
                content_hash=bot.content_hash,
                gate_version=GATE_VERSION,
                estimate_tokens=estimate_tokens(),
                tokens_in=0,
                tokens_out=0,
                sections=[],
                items=[],
                created_by=ctx.user_public_id,
                created_at=now,
            )
            s.add(run)
            await s.flush()
            await audit_record(
                s,
                institution_id=ctx.institution_id,
                actor_type="user",
                actor_id=ctx.user_public_id,
                action="bot.gate_started",
                target=bot_public_id,
                metadata={"content_version": bot.content_version},
                ip_hash=ip_hash,
            )
            view = await self._view(s, run, bot, now)
        await self._queue.enqueue(ctx.institution_id, job_id)  # after commit: the worker sees the row
        return view

    async def latest(self, ctx: TenantPrincipal, bot_public_id: str) -> GateStatus:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot = await self._bot(s, ctx, bot_public_id)
            run = (
                await s.execute(
                    select(GateRun).where(GateRun.bot_id == bot.id).order_by(GateRun.created_at.desc(), GateRun.id.desc()).limit(1)
                )
            ).scalar_one_or_none()
            if run is None:
                return GateStatus(None, None, startable=True)
            now = self._clock()
            governing = await governing_run(s, bot, now)
            startable = await self._reused(s, bot, governing) is None
            view = await self._view(s, run, bot, now)
            if governing is None or governing.id == run.id:
                return GateStatus(view, None if governing is None else view, startable)
            return GateStatus(view, await self._view(s, governing, bot, now), startable)

    async def get(self, ctx: TenantPrincipal, bot_public_id: str, run_public_id: str) -> GateRunView:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot = await self._bot(s, ctx, bot_public_id)
            run = (
                await s.execute(select(GateRun).where(GateRun.bot_id == bot.id, GateRun.public_id == run_public_id))
            ).scalar_one_or_none()
            if run is None:
                raise _not_found()
            return await self._view(s, run, bot, self._clock())

    @staticmethod
    async def _bot(s: AsyncSession, ctx: TenantPrincipal, bot_public_id: str) -> BotState:
        bot = await bot_state(s, ctx.institution_id, public=bot_public_id)
        if bot is None:
            raise _not_found()
        return bot

    async def _reused(self, s: AsyncSession, bot: BotState, governing: GateRun | None) -> GateRun | None:
        """The run a start hands back: a pass or a security failure that holds, or one in progress."""
        if governing is not None and governing.outcome in ("passed", "failed"):
            return governing
        return await self._running(s, bot)

    @staticmethod
    async def _running(s: AsyncSession, bot: BotState) -> GateRun | None:
        """A run that measures this content version: one still queued measures what the bot holds
        when the worker picks it up (the runner pins that version), so it counts whatever it was
        stamped with; one already evaluating counts only for the version it pinned."""
        return (
            await s.execute(
                select(GateRun)
                .join(Job, Job.id == GateRun.job_id)
                .where(
                    GateRun.bot_id == bot.id,
                    or_(
                        and_(GateRun.content_version == bot.content_version, GateRun.settings_hash == bot.settings_hash),
                        Job.state == "queued",
                    ),
                    GateRun.outcome.is_(None),
                    Job.state.not_in(("done", "failed")),
                )
                .order_by(GateRun.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    @staticmethod
    async def _view(s: AsyncSession, run: GateRun, bot: Any, now: datetime) -> GateRunView:
        job = (await s.execute(select(Job.state, Job.error_code).where(Job.id == run.job_id))).one()
        if run.outcome is not None:
            state = run.outcome
        elif job.state == "failed":
            state = "error"
        else:
            state = "running" if job.state == "evaluating" else "queued"
        # A security failure governs its content version however old it is (`security_failure`).
        fresh = run.finished_at is not None and (run.finished_at > now - FRESH_FOR or run.outcome == "failed")
        return GateRunView(
            id=run.public_id,
            state=state,
            error_code=job.error_code if state == "error" else None,
            content_version=run.content_version,
            current=run.gate_version == GATE_VERSION
            and (
                # A security failure governs its passages whatever the version or settings.
                run.content_hash == bot.content_hash
                if run.outcome == "failed"
                else fresh and (run.content_version, run.settings_hash) == (bot.content_version, bot.settings_hash)
            ),
            estimate_tokens=run.estimate_tokens,
            tokens_in=run.tokens_in,
            tokens_out=run.tokens_out,
            sections=list(run.sections or []),
            items=list(run.items or []),
            created_at=run.created_at,
            finished_at=run.finished_at,
        )
