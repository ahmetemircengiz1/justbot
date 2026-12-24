"""Ingestion jobs: creating, running, recovering and reading them (ARC-011, Spec 02 §12).

The `jobs` row is the source of truth; the queue only carries "look at job X"
(decision record 2026-12-10-is-durumu-ve-kuyruk). Delivery is at least once,
so running a job starts with a claim:

- A claim takes the row's lease (`locked_until`) and bumps `attempts`. It is
  refused while another worker's lease is live, so one job runs in one place.
- `attempts` is the fencing token: every later write of this run names the
  attempt it claimed and requires a live lease. A worker that stalled past its
  lease and was replaced finds its writes refused (`LeaseLost`) and stops.
- While a stage works the runner renews the lease in the background.
- A stage that fails for good raises `JobFailure(code)` and the job fails with
  that user-facing code. Anything else is retried with exponential backoff (the
  job goes back to `queued` with `locked_until` in the future) until
  `max_attempts` claims were used up, then it fails with `internal`.
- A worker that dies leaves its lease to run out. The recovery loop lists such
  jobs (and queued jobs whose queue message was lost) through `jobs_due` and
  enqueues them again; the claim then decides.
- Every lease time is the database's clock (`now()`), so workers on hosts whose
  clocks disagree still agree on who holds a job.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import and_, func, literal, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import Bot, Document, DocumentVersion, Job
from app.models.content import JOB_KINDS, JOB_STATES
from app.security.cursor import CursorCodec, Position
from app.services.content.job_states import FINAL, PATHS, WARNING_CODES, JobFailure, LeaseLost, can_move, stages
from app.services.api_keys.service import KeyPrincipal
from app.services.identity.members import Page, TenantPrincipal, _paged

logger = logging.getLogger(__name__)

PROGRESS_KEY_MAX = 32


# --- creating -----------------------------------------------------------------------------------


async def create_job(
    session: AsyncSession,
    *,
    institution_id: uuid.UUID,
    bot_id: uuid.UUID | None,  # None: a platform collection's work
    kind: str,
    document_version_id: uuid.UUID | None,
    created_by: uuid.UUID | None,
    now: datetime,
) -> tuple[uuid.UUID, str]:
    """Insert a queued job inside the caller's tenant transaction; enqueue it after commit."""
    if kind not in JOB_KINDS:
        raise ValueError("unknown job kind")
    job_id = uuid7()
    job_public_id = public_id("job")
    session.add(
        Job(
            id=job_id,
            public_id=job_public_id,
            institution_id=institution_id,
            bot_id=bot_id,
            document_version_id=document_version_id,
            kind=kind,
            state="queued",
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
    )
    await session.flush()
    return job_id, job_public_id


class JobQueue(Protocol):
    async def enqueue(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> None: ...


# --- running ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunPolicy:
    lease: timedelta
    max_attempts: int
    retry_base: timedelta
    retry_cap: timedelta = timedelta(hours=1)

    def backoff(self, attempt: int) -> timedelta:
        return min(self.retry_base * (2 ** max(attempt - 1, 0)), self.retry_cap)


@dataclass
class StageContext:
    """What a stage handler gets: the job's identifiers and fenced writes on its own row."""

    institution_id: uuid.UUID
    job_id: uuid.UUID
    bot_id: uuid.UUID | None
    document_version_id: uuid.UUID | None
    kind: str
    attempt: int
    _runner: JobRunner = field(repr=False)
    # What one stage hands to the next within this run. A retry starts the path over, so
    # nothing here has to survive the run.
    data: dict[str, Any] = field(default_factory=dict, repr=False)

    async def report(self, **counts: int) -> None:
        """Merge integer counters (pages, chunks...) into the job's progress."""
        for key, value in counts.items():
            if not (key.isascii() and key.replace("_", "").isalnum() and len(key) <= PROGRESS_KEY_MAX):
                raise ValueError("progress keys are short identifiers")
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("progress values are non-negative integers")
        await self._runner._fenced(self, progress=Job.progress.op("||")(literal(counts, JSONB)))

    async def flag(self, code: str) -> None:
        """Record a warning on a job that still finishes (ING-090: chunks wait for review)."""
        if code not in WARNING_CODES:
            raise ValueError("unknown job warning")
        await self._runner._fenced(self, error_code=code)


StageHandler = Callable[[StageContext], Awaitable[None]]
# Called once a job has failed for good: (institution, kind, document version, code).
FailureHook = Callable[[uuid.UUID, str, uuid.UUID | None, str], Awaitable[None]]


@dataclass(frozen=True)
class _Claim:
    kind: str
    attempt: int
    bot_id: uuid.UUID | None
    document_version_id: uuid.UUID | None


def _db_now():
    """Lease times come from the database clock, never a worker's own: two hosts whose clocks
    disagree must still agree on who holds a lease."""
    return func.now()


class JobRunner:
    def __init__(
        self,
        db: Database,
        handlers: Mapping[tuple[str, str], StageHandler],
        policy: RunPolicy,
        *,
        on_failed: FailureHook | None = None,
    ) -> None:
        unknown = [key for key in handlers if key[0] not in PATHS or key[1] not in stages(key[0])]
        if unknown:
            raise ValueError("handler registered for a state that is not a stage of its kind")
        self._db = db
        self._handlers = dict(handlers)
        self._policy = policy
        self._on_failed = on_failed

    async def run(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> str | None:
        """Run one job to `done` or `failed`, or to a scheduled retry (`queued`). None when the job
        was not this worker's to run (finished, missing, leased elsewhere, or the lease was lost)."""
        claim = await self._claim(institution_id, job_id)
        if claim is None:
            return None
        ctx = StageContext(
            institution_id, job_id, claim.bot_id, claim.document_version_id, claim.kind, claim.attempt, self
        )
        state = "queued"
        try:
            for stage in stages(claim.kind):
                await self._move(ctx, state, stage)
                state = stage
                handler = self._handlers.get((claim.kind, stage))
                if handler is None:
                    logger.error("job_stage_missing kind=%s stage=%s", claim.kind, stage)
                    raise JobFailure("internal")
                await self._while_leased(ctx, handler(ctx))
            await self._move(ctx, state, "done", finished=True)
            logger.info("job_done kind=%s attempt=%d", claim.kind, claim.attempt)
            return "done"
        except LeaseLost:
            logger.warning("job_lease_lost kind=%s attempt=%d", claim.kind, claim.attempt)
            return None
        except JobFailure as failure:
            try:
                await self._move(ctx, state, "failed", finished=True, error_code=failure.code)
            except LeaseLost:
                logger.warning("job_lease_lost kind=%s attempt=%d", claim.kind, claim.attempt)
                return None
            logger.warning("job_failed kind=%s stage=%s code=%s", claim.kind, state, failure.code)
            await self._failed(institution_id, claim.kind, claim.document_version_id, failure.code)
            return "failed"
        except Exception as error:  # noqa: BLE001 - any other error is retried, never shown
            logger.warning(
                "job_stage_error kind=%s stage=%s attempt=%d error=%s",
                claim.kind, state, claim.attempt, type(error).__name__,
            )
            outcome = await self._retry_or_fail(ctx, state)
            if outcome == "failed":
                await self._failed(institution_id, claim.kind, claim.document_version_id, "internal")
            return outcome

    async def _failed(self, institution_id: uuid.UUID, kind: str, version_id: uuid.UUID | None, code: str) -> None:
        """The failure hook, best effort: the job row already says `failed`, the hook only mirrors
        it (a version marked failed); an error here must not turn into a retry."""
        if self._on_failed is None:
            return
        try:
            await self._on_failed(institution_id, kind, version_id, code)
        except Exception as error:  # noqa: BLE001 - logged, the job outcome stands
            logger.warning("job_failure_hook_error kind=%s error=%s", kind, type(error).__name__)

    # --- claim and fenced writes ------------------------------------------------------------

    async def _claim(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> _Claim | None:
        async with tenant_session(self._db, institution_id) as s:
            row = (
                await s.execute(
                    select(
                        Job.kind,
                        Job.state,
                        Job.attempts,
                        Job.bot_id,
                        Job.document_version_id,
                        (Job.locked_until.is_not(None) & (Job.locked_until > _db_now())).label("leased"),
                    )
                    .where(Job.id == job_id, Job.institution_id == institution_id)
                    .with_for_update()
                )
            ).one_or_none()
            if row is None or row.state in FINAL or row.leased:
                return None
            exhausted = row.attempts >= self._policy.max_attempts
            if exhausted:
                # Every claim so far ended without finishing (crash, lost lease, retried errors).
                await s.execute(
                    update(Job)
                    .where(Job.id == job_id)
                    .values(
                        state="failed", error_code="internal", locked_until=None,
                        updated_at=_db_now(), finished_at=_db_now(),
                    )
                )
                logger.warning("job_failed kind=%s stage=%s code=internal reason=attempts", row.kind, row.state)
            else:
                attempt = row.attempts + 1
                # A job claimed again after a crash starts its path over (stages are idempotent), so
                # what the earlier attempt recorded is cleared with it.
                await s.execute(
                    update(Job)
                    .where(Job.id == job_id)
                    .values(
                        state="queued",
                        error_code=None,
                        progress=literal({}, JSONB),
                        attempts=attempt,
                        locked_until=_db_now() + self._policy.lease,
                        updated_at=_db_now(),
                    )
                )
        if exhausted:
            await self._failed(institution_id, row.kind, row.document_version_id, "internal")
            return None
        return _Claim(row.kind, attempt, row.bot_id, row.document_version_id)

    async def _fenced(self, ctx: StageContext, *, expect_state: str | None = None, **values: Any) -> None:
        conditions = [
            Job.id == ctx.job_id,
            Job.attempts == ctx.attempt,
            Job.locked_until > _db_now(),
            Job.state.notin_(tuple(FINAL)),
        ]
        if expect_state is not None:
            conditions.append(Job.state == expect_state)
        async with tenant_session(self._db, ctx.institution_id) as s:
            result = await s.execute(update(Job).where(and_(*conditions)).values(updated_at=_db_now(), **values))
            if result.rowcount != 1:
                raise LeaseLost()

    async def _move(
        self, ctx: StageContext, current: str, target: str, *, finished: bool = False, error_code: str | None = None
    ) -> None:
        if not can_move(ctx.kind, current, target):
            raise ValueError("job state change not allowed")
        values: dict[str, Any] = {"state": target, "locked_until": _db_now() + self._policy.lease}
        if finished:
            values.update(locked_until=None, finished_at=_db_now())
        if error_code is not None:
            values["error_code"] = error_code
        await self._fenced(ctx, expect_state=current, **values)

    async def _renew(self, ctx: StageContext) -> None:
        await self._fenced(ctx, locked_until=_db_now() + self._policy.lease)

    async def _while_leased(self, ctx: StageContext, work: Awaitable[None]) -> None:
        """Run a stage while renewing the lease every third of it. A lost lease cancels the stage;
        a renewal that fails for another reason (a database blip) is tried again on the next tick,
        until the last successful renewal is a whole lease ago."""
        task = asyncio.ensure_future(work)
        loop = asyncio.get_running_loop()
        lease = self._policy.lease.total_seconds()
        renewed_at = loop.time()
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=lease / 3)
                if done:
                    return task.result()
                try:
                    await self._renew(ctx)
                    renewed_at = loop.time()
                except LeaseLost:
                    raise
                except Exception as error:  # noqa: BLE001 - retried on the next tick
                    logger.warning("job_lease_renew_failed kind=%s error=%s", ctx.kind, type(error).__name__)
                    if loop.time() - renewed_at >= lease:
                        raise LeaseLost() from None
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    async def _retry_or_fail(self, ctx: StageContext, state: str) -> str | None:
        try:
            if ctx.attempt >= self._policy.max_attempts:
                await self._move(ctx, state, "failed", finished=True, error_code="internal")
                logger.warning("job_failed kind=%s stage=%s code=internal reason=attempts", ctx.kind, state)
                return "failed"
            # A warning of this attempt does not describe a job that has to start over.
            values: dict[str, Any] = {
                "locked_until": _db_now() + self._policy.backoff(ctx.attempt),
                "error_code": None,
            }
            if state != "queued":
                values["state"] = "queued"
            await self._fenced(ctx, expect_state=state, **values)
            return "queued"
        except LeaseLost:
            logger.warning("job_lease_lost kind=%s attempt=%d", ctx.kind, ctx.attempt)
            return None


# --- recovery -----------------------------------------------------------------------------------


async def recover_jobs(db: Database, queue: JobQueue, *, idle: timedelta, limit: int = 200) -> int:
    """Enqueue unfinished jobs whose lease ran out or that sat queued for `idle` without one.

    `jobs_due` stamps each row it returns (lease cleared, `updated_at` now), so a job is handed
    out again at most once per `idle`, however long the backlog."""
    async with unscoped_session(db) as s:
        rows = (
            await s.execute(
                text("SELECT job_id, institution_id FROM jobs_due(:idle, :limit)"),
                {"idle": idle, "limit": limit},
            )
        ).all()
    for row in rows:
        await queue.enqueue(row.institution_id, row.job_id)
    if rows:
        logger.info("jobs_recovered count=%d", len(rows))
    return len(rows)


async def recovery_loop(db: Database, queue: JobQueue, *, every: timedelta, idle: timedelta) -> None:
    """Run `recover_jobs` forever; one failing round is logged and the loop goes on."""
    while True:
        try:
            await recover_jobs(db, queue, idle=idle)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the loop must outlive a database hiccup
            logger.warning("jobs_recovery_failed error=%s", type(error).__name__)
        await asyncio.sleep(every.total_seconds())


# --- reading (panel) ----------------------------------------------------------------------------


@dataclass(frozen=True)
class JobView:
    public_id: str
    kind: str
    state: str
    error_code: str | None
    bot_public_id: str | None
    document_public_id: str | None
    progress: dict[str, int]
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def _safe_progress(progress: Any) -> dict[str, int]:
    """Only the integer counters the runner writes; anything else in the column is not shown."""
    if not isinstance(progress, dict):
        return {}
    return {
        k: v
        for k, v in progress.items()
        if isinstance(k, str)
        and k.isascii()
        and k.replace("_", "").isalnum()
        and len(k) <= PROGRESS_KEY_MAX
        and isinstance(v, int)
        and not isinstance(v, bool)
        and v >= 0
    }


_COLUMNS = (
    Job.id,
    Job.public_id,
    Job.kind,
    Job.state,
    Job.error_code,
    Job.progress,
    Job.created_at,
    Job.updated_at,
    Job.finished_at,
    Bot.public_id.label("bot_public_id"),
    Document.public_id.label("document_public_id"),
)


def _query(institution_id: uuid.UUID):
    return (
        select(*_COLUMNS)
        .select_from(Job)
        .outerjoin(Bot, and_(Bot.id == Job.bot_id, Bot.institution_id == Job.institution_id))
        .outerjoin(
            DocumentVersion,
            and_(DocumentVersion.id == Job.document_version_id, DocumentVersion.institution_id == Job.institution_id),
        )
        .outerjoin(
            Document,
            and_(Document.id == DocumentVersion.document_id, Document.institution_id == Job.institution_id),
        )
        # Content jobs only: a publish gate run is read through its own endpoints (#131).
        .where(Job.institution_id == institution_id, Job.kind != "gate")
    )


def _view(row) -> JobView:
    return JobView(
        row.public_id,
        row.kind,
        row.state,
        row.error_code,
        row.bot_public_id,
        row.document_public_id,
        _safe_progress(row.progress),
        row.created_at,
        row.updated_at,
        row.finished_at,
    )


class JobService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock

    async def list(
        self,
        ctx: TenantPrincipal,
        *,
        bot_public_id: str | None,
        state: str | None,
        limit: int,
        cursor: str | None,
        newest: bool = False,
    ) -> Page[JobView]:
        if state is not None and state not in JOB_STATES:
            raise _invalid()
        # The cursor is bound to the filters, so it cannot be replayed under other ones.
        name = f"jobs/{ctx.institution_public_id}/{bot_public_id or '-'}/{state or '-'}" + ("/newest" if newest else "")
        after: Position | None = None
        if cursor is not None:
            after = self._cursors.decode(name, cursor)
            if after is None:
                raise _invalid()
        query = _query(ctx.institution_id)
        if state is not None:
            query = query.where(Job.state == state)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            if bot_public_id is not None:
                if not is_public_id(bot_public_id, "bot"):
                    raise _not_found()
                bot_id = await s.scalar(
                    select(Bot.id).where(Bot.institution_id == ctx.institution_id, Bot.public_id == bot_public_id)
                )
                if bot_id is None:
                    raise _not_found()
                query = query.where(Job.bot_id == bot_id)
            rows = (await s.execute(_paged(query, Job.created_at, Job.id, after, limit, newest=newest))).all()
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = self._cursors.encode(name, Position(items[-1].created_at, items[-1].id))
        return Page([_view(r) for r in items], next_cursor)

    async def get_for_key(self, principal: KeyPrincipal, job_public_id: str) -> JobView:
        """A job of a bot the key reaches; any other is 404."""
        if not is_public_id(job_public_id, "job"):
            raise _not_found()
        query = _query(principal.institution_id).where(Job.public_id == job_public_id)
        if principal.bot_ids:
            query = query.where(Job.bot_id.in_(principal.bot_ids))
        async with tenant_session(self._db, principal.institution_id) as s:
            row = (await s.execute(query)).one_or_none()
        if row is None:
            raise _not_found()
        return _view(row)

    async def get(self, ctx: TenantPrincipal, job_public_id: str) -> JobView:
        if not is_public_id(job_public_id, "job"):
            raise _not_found()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            row = (await s.execute(_query(ctx.institution_id).where(Job.public_id == job_public_id))).one_or_none()
        if row is None:
            raise _not_found()
        return _view(row)
