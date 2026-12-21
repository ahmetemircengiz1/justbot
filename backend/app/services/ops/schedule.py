"""Scheduled worker jobs (OPS-060, issue #163): once per interval across workers, never twice at
the same time.

Every periodic job of the worker runs through `Scheduler.forever`. Before a run the worker
claims the job's row in `scheduled_jobs` (migration 032): the claim succeeds only when no lease
is held and the last start is at least `CLAIM_SHARE` of an interval ago (so workers waking
together run it once). A refused worker sleeps until the job is next due (the last start plus a
whole interval), so the job keeps its interval however many workers there are.

The lease is renewed while the job runs, so a worker that dies mid-run blocks the job for one
lease at most; a run is cut at its limit (most of an interval, at least 15 min, never past its
stale alert), so a hung call never holds the job past its next run. Each
claim writes a fresh `holder` token: renewing and releasing match it, so a run whose lease
lapsed and was taken over touches nothing of the new holder's, whatever the timing.

Each worker also marks the jobs it runs as seen (`announce`). The metrics expose the jobs seen
in the last `RETIRED_AFTER`, so a job whose provider was turned off leaves them, while a job
that is registered but stuck keeps alerting (`ScheduledJobStale`). Jobs must still be
idempotent: a lease can lapse under a run whose worker is starved.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db import Database, unscoped_session
from app.models.schedule import ScheduledJob

logger = logging.getLogger(__name__)

DEFAULT_LEASE = timedelta(minutes=10)
MIN_LIMIT = timedelta(minutes=15)
# ScheduledJobStale fires after three intervals plus this without a success (alerts.yml). The
# next run starts up to an interval after the last success ended, so a run must end within two
# intervals plus this: a slow healthy run never pages and a hung one never hides.
ALERT_GRACE = timedelta(seconds=900)
RETRY = timedelta(minutes=5)  # after a claim that failed (database away), at most
MIN_WAIT = timedelta(seconds=1)
ANNOUNCE_EVERY = timedelta(minutes=5)
# A row no worker has announced for this long is a job no code runs any more: it leaves the
# metrics. Every worker down hides nothing for this long, so the stale alerts keep firing.
RETIRED_AFTER = timedelta(days=7)
CLAIM_SHARE = 0.9


class Partial(int):
    """What a pass returns when its budget ran out with work left: the job succeeded, but its
    backlog is recorded (`backlog_since`) until a pass finishes, and alerts if it lasts."""


@dataclass(frozen=True)
class Job:
    name: str  # ^[a-z][a-z0-9_]{0,39}$, a metric label too
    every: timedelta
    run: Callable[[], Awaitable[object]]
    lease: timedelta = DEFAULT_LEASE
    timeout: timedelta | None = None  # None: most of an interval, at least MIN_LIMIT

    def __post_init__(self) -> None:
        if self.limit > 2 * self.every + ALERT_GRACE:
            raise ValueError(f"job {self.name}: its time limit outlasts its stale alert")

    @property
    def limit(self) -> timedelta:
        """A hung run is cut here: before the next run is due, so it never costs one."""
        if self.timeout is not None:
            return self.timeout
        return max(MIN_LIMIT, timedelta(seconds=self.every.total_seconds() * CLAIM_SHARE))


@dataclass(frozen=True)
class JobState:
    name: str
    every_seconds: int
    last_ok_at: datetime | None
    last_failed_at: datetime | None
    backlog_since: datetime | None = None


class Scheduler:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def _claim(self, job: Job) -> uuid.UUID | None:
        """This run's holder token when this worker may run `job` now; None when another holds
        it or ran it within the interval."""
        gap = timedelta(seconds=job.every.total_seconds() * CLAIM_SHARE)
        row = ScheduledJob.__table__.c
        holder = uuid.uuid4()
        stmt = insert(ScheduledJob).values(
            name=job.name,
            every_seconds=max(1, int(job.every.total_seconds())),
            holder=holder,
            lease_until=func.now() + job.lease,
            last_started_at=func.now(),
            seen_at=func.now(),
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["name"],
            set_={
                "every_seconds": stmt.excluded.every_seconds,
                "holder": stmt.excluded.holder,
                "lease_until": stmt.excluded.lease_until,
                "last_started_at": stmt.excluded.last_started_at,
                "seen_at": stmt.excluded.seen_at,
            },
            where=and_(
                or_(row.lease_until.is_(None), row.lease_until < func.now()),
                or_(row.last_started_at.is_(None), row.last_started_at <= func.now() - gap),
            ),
        ).returning(ScheduledJob.holder)
        async with unscoped_session(self._db) as s:
            return (await s.execute(stmt)).scalar_one_or_none()

    async def _next_due(self, job: Job) -> timedelta:
        """How long until a refused job is due: its last start plus a whole interval, or the end of
        a lease still held past that; never more than an interval."""
        due = ScheduledJob.last_started_at + job.every
        free = func.coalesce(ScheduledJob.lease_until, due)
        async with unscoped_session(self._db) as s:
            left = (
                await s.execute(
                    select(func.extract("epoch", func.greatest(due, free) - func.now())).where(
                        ScheduledJob.name == job.name
                    )
                )
            ).scalar_one_or_none()
        if left is None:
            return MIN_WAIT
        return min(job.every, max(MIN_WAIT, timedelta(seconds=float(left))))

    async def _renew(self, job: Job, holder: uuid.UUID) -> bool:
        async with unscoped_session(self._db) as s:
            return (
                await s.execute(
                    update(ScheduledJob)
                    .where(ScheduledJob.name == job.name, ScheduledJob.holder == holder)
                    .values(lease_until=func.now() + job.lease)
                    .returning(ScheduledJob.name)
                )
            ).scalar_one_or_none() is not None

    async def _keep(self, job: Job, holder: uuid.UUID) -> None:
        """Renew the lease at a third of its length while the job runs."""
        while True:
            await asyncio.sleep(job.lease.total_seconds() / 3)
            try:
                if not await self._renew(job, holder):
                    logger.warning("scheduled_job_lease_lost name=%s", job.name)
                    return
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - two more tries before the lease lapses
                logger.warning("scheduled_job_renew_failed name=%s error=%s", job.name, type(error).__name__)

    async def _finish(self, job: Job, holder: uuid.UUID, ok: bool | None, partial: bool = False) -> None:
        """Release this run's lease (only if still its own); record the outcome (None: stopped)."""
        values: dict[str, object] = {"lease_until": None, "holder": None}
        if ok is True:
            values["last_ok_at"] = func.now()
            values["backlog_since"] = (
                func.coalesce(ScheduledJob.backlog_since, func.now()) if partial else None
            )
        elif ok is False:
            values["last_failed_at"] = func.now()
        async with unscoped_session(self._db) as s:
            await s.execute(
                update(ScheduledJob)
                .where(ScheduledJob.name == job.name, ScheduledJob.holder == holder)
                .values(**values)
            )

    async def run_once(self, job: Job) -> bool | None:
        """Run `job` if this worker may; True: it ran and succeeded, False: it failed, None: skipped."""
        holder = await self._claim(job)
        if holder is None:
            return None
        keeper = asyncio.create_task(self._keep(job, holder))
        ok: bool | None = None
        partial = False
        try:
            result = await asyncio.wait_for(job.run(), timeout=job.limit.total_seconds())
            ok = True
            if isinstance(result, Partial):
                partial = True
                logger.warning("scheduled_job_budget_spent name=%s done=%d", job.name, int(result))
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            ok = False
            logger.warning("scheduled_job_timed_out name=%s", job.name)
        except Exception:  # noqa: BLE001 - logged; the next interval tries again
            ok = False
            logger.exception("scheduled_job_failed name=%s", job.name)
        finally:
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper
            try:
                await asyncio.shield(self._finish(job, holder, ok, partial))
            except Exception as error:  # noqa: BLE001 - the lease lapses on its own
                logger.warning("scheduled_job_release_failed name=%s error=%s", job.name, type(error).__name__)
        return ok

    async def forever(self, job: Job) -> None:
        while True:
            try:
                outcome = await self.run_once(job)
                # After a run, a whole interval; refused, until the job is next due.
                wait = job.every if outcome is not None else await self._next_due(job)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - the database may be away; try again soon
                logger.warning("scheduled_job_claim_failed name=%s error=%s", job.name, type(error).__name__)
                wait = min(job.every, RETRY)
            await asyncio.sleep(wait.total_seconds())

    async def announce(self, jobs: Sequence[Job], *, every: timedelta = ANNOUNCE_EVERY) -> None:
        """Mark the jobs this worker runs as seen, with their current interval (which the alert
        reads), for as long as it lives."""
        while True:
            try:
                async with unscoped_session(self._db) as s:
                    for job in jobs:
                        await s.execute(
                            update(ScheduledJob)
                            .where(ScheduledJob.name == job.name)
                            .values(seen_at=func.now(), every_seconds=max(1, int(job.every.total_seconds())))
                        )
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - tried again next time
                logger.warning("scheduled_job_announce_failed error=%s", type(error).__name__)
            await asyncio.sleep(every.total_seconds())


async def job_states(db: Database) -> list[JobState]:
    """Jobs some worker announced within `RETIRED_AFTER`."""
    async with unscoped_session(db) as s:
        rows = (
            await s.execute(
                select(
                    ScheduledJob.name,
                    ScheduledJob.every_seconds,
                    ScheduledJob.last_ok_at,
                    ScheduledJob.last_failed_at,
                    ScheduledJob.backlog_since,
                )
                .where(ScheduledJob.seen_at > func.now() - RETIRED_AFTER)
                .order_by(ScheduledJob.name)
            )
        ).all()
    return [JobState(*row) for row in rows]
