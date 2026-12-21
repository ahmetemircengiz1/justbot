"""Scheduled worker jobs (OPS-060, issue #163): once per interval across workers, never twice at
the same time.

Every periodic job of the worker runs through `Scheduler.forever`. Before a run the worker
claims the job's row in `scheduled_jobs` (migration 032): the claim succeeds only when no lease
is held and the last start is at least `CLAIM_SHARE` of an interval ago, so with any number of
workers a job starts once per interval. The lease is short and renewed while the job runs, so a
worker that dies mid-run blocks the job for one lease at most. The lease names its holder by
its end time: a run whose lease lapsed and was taken over neither renews nor releases the new
holder's. A refused claim is tried again after `RETRY` (not a whole interval), so a restart
never pushes a daily job a day further.

The row also records the last success and failure, which `/metrics` exposes so a stalled job
raises an alert (`ScheduledJobStale`). Jobs must still be idempotent: a lease can lapse under a
run that is merely slow.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db import Database, unscoped_session
from app.models.schedule import ScheduledJob

logger = logging.getLogger(__name__)

DEFAULT_LEASE = timedelta(minutes=2)
RETRY = timedelta(minutes=5)  # a refused or failed claim, at most; shorter jobs retry at their interval
# A row not started for this long (and three intervals) is a job no worker registers any more
# (its provider was turned off): it leaves the metrics. When no row is left, the alert fires.
RETIRED_AFTER = timedelta(days=7)
CLAIM_SHARE = 0.9  # of an interval since the last start, so workers waking together run it once


@dataclass(frozen=True)
class Job:
    name: str  # ^[a-z][a-z0-9_]{0,39}$, a metric label too
    every: timedelta
    run: Callable[[], Awaitable[object]]
    lease: timedelta = DEFAULT_LEASE


@dataclass(frozen=True)
class JobState:
    name: str
    every_seconds: int
    last_ok_at: datetime | None
    last_failed_at: datetime | None


class Scheduler:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def _claim(self, job: Job) -> datetime | None:
        """The lease's end when this worker may run `job` now; None when another holds it or ran
        it within the interval."""
        gap = timedelta(seconds=job.every.total_seconds() * CLAIM_SHARE)
        row = ScheduledJob.__table__.c
        stmt = insert(ScheduledJob).values(
            name=job.name,
            every_seconds=max(1, int(job.every.total_seconds())),
            lease_until=func.now() + job.lease,
            last_started_at=func.now(),
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["name"],
            set_={
                "every_seconds": stmt.excluded.every_seconds,
                "lease_until": stmt.excluded.lease_until,
                "last_started_at": stmt.excluded.last_started_at,
            },
            where=and_(
                or_(row.lease_until.is_(None), row.lease_until < func.now()),
                or_(row.last_started_at.is_(None), row.last_started_at <= func.now() - gap),
            ),
        ).returning(ScheduledJob.lease_until)
        async with unscoped_session(self._db) as s:
            return (await s.execute(stmt)).scalar_one_or_none()

    async def _renew(self, job: Job, lease: datetime) -> datetime | None:
        """Extend this run's own lease; None when it is no longer its own."""
        async with unscoped_session(self._db) as s:
            return (
                await s.execute(
                    update(ScheduledJob)
                    .where(ScheduledJob.name == job.name, ScheduledJob.lease_until == lease)
                    .values(lease_until=func.now() + job.lease)
                    .returning(ScheduledJob.lease_until)
                )
            ).scalar_one_or_none()

    async def _keep(self, job: Job, held: list[datetime]) -> None:
        """Renew the lease at a third of its length while the job runs."""
        while True:
            await asyncio.sleep(job.lease.total_seconds() / 3)
            try:
                renewed = await self._renew(job, held[0])
            except Exception as error:  # noqa: BLE001 - two more tries before the lease lapses
                logger.warning("scheduled_job_renew_failed name=%s error=%s", job.name, type(error).__name__)
                continue
            if renewed is None:
                logger.warning("scheduled_job_lease_lost name=%s", job.name)
                return
            held[0] = renewed

    async def _finish(self, job: Job, lease: datetime, ok: bool | None) -> None:
        """Release this run's lease (only if still its own); record the outcome (None: stopped)."""
        values: dict[str, object] = {"lease_until": None}
        if ok is True:
            values["last_ok_at"] = func.now()
        elif ok is False:
            values["last_failed_at"] = func.now()
        async with unscoped_session(self._db) as s:
            await s.execute(
                update(ScheduledJob)
                .where(ScheduledJob.name == job.name, ScheduledJob.lease_until == lease)
                .values(**values)
            )

    async def run_once(self, job: Job) -> bool | None:
        """Run `job` if this worker may; True: it ran and succeeded, False: it failed, None: skipped."""
        lease = await self._claim(job)
        if lease is None:
            return None
        held = [lease]
        keeper = asyncio.create_task(self._keep(job, held))
        ok: bool | None = None
        try:
            await job.run()
            ok = True
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - logged; the next interval tries again
            ok = False
            logger.exception("scheduled_job_failed name=%s", job.name)
        finally:
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper
            try:
                await asyncio.shield(self._finish(job, held[0], ok))
            except Exception as error:  # noqa: BLE001 - the lease lapses on its own
                logger.warning("scheduled_job_release_failed name=%s error=%s", job.name, type(error).__name__)
        return ok

    async def forever(self, job: Job) -> None:
        while True:
            outcome: bool | None = None
            try:
                outcome = await self.run_once(job)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - the database may be away; try again soon
                logger.warning("scheduled_job_claim_failed name=%s error=%s", job.name, type(error).__name__)
            # After a run, a whole interval; a refused or failed claim is tried again sooner.
            wait = job.every if outcome is not None else min(job.every, RETRY)
            await asyncio.sleep(wait.total_seconds())


async def job_states(db: Database) -> list[JobState]:
    """Jobs some worker still runs: a row not started for `RETIRED_AFTER` (and three of its
    intervals) is left out."""
    window = func.make_interval(
        0, 0, 0, 0, 0, 0, func.greatest(ScheduledJob.every_seconds * 3, int(RETIRED_AFTER.total_seconds()))
    )
    async with unscoped_session(db) as s:
        rows = (
            await s.execute(
                select(
                    ScheduledJob.name, ScheduledJob.every_seconds, ScheduledJob.last_ok_at, ScheduledJob.last_failed_at
                )
                .where(ScheduledJob.last_started_at > func.now() - window)
                .order_by(ScheduledJob.name)
            )
        ).all()
    return [JobState(*row) for row in rows]
