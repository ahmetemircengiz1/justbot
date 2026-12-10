"""Task definitions: thin shells over `services/` (decision record 2026-12-07-is-kuyrugu-taskiq).

`justbot.run_job` carries only "look at job X of institution Y"; the `jobs` row
is the source of truth and the claim in `JobRunner` makes duplicate deliveries
harmless (decision record 2026-12-10-is-durumu-ve-kuyruk). The worker also runs
the recovery loop that re-enqueues jobs a crashed worker left behind.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import timedelta

from taskiq import TaskiqEvents, TaskiqState

from app.clock import system_clock
from app.config import Settings, get_settings
from app.db import create_database
from app.services.content.jobs import JobRunner, RunPolicy, StageHandler, recovery_loop
from app.workers.broker import broker

logger = logging.getLogger(__name__)

# Stage handlers by (job kind, stage). The ingestion stages land here issue by issue
# (#36-#45); until a kind has all of its stages a job of that kind fails with `internal`.
STAGE_HANDLERS: dict[tuple[str, str], StageHandler] = {}


class TaskiqJobQueue:
    """Enqueues `justbot.run_job`; used by the recovery loop here and by the API (#36)."""

    async def enqueue(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> None:
        await run_job.kiq(str(institution_id), str(job_id))


def run_policy(settings: Settings) -> RunPolicy:
    return RunPolicy(
        lease=timedelta(seconds=settings.job_lease_seconds),
        max_attempts=settings.job_max_attempts,
        retry_base=timedelta(seconds=settings.job_retry_base_seconds),
    )


@broker.task(task_name="justbot.heartbeat")
async def heartbeat(sequence: int) -> int:
    """Liveness probe for the queue: echoes its input. Idempotent."""
    logger.info("worker_heartbeat sequence=%d", sequence)
    return sequence


@broker.task(task_name="justbot.run_job")
async def run_job(institution_id: str, job_id: str) -> str | None:
    """Run one ingestion job. Idempotent: a finished or elsewhere-leased job is left alone."""
    try:
        institution, job = uuid.UUID(institution_id), uuid.UUID(job_id)
    except (TypeError, ValueError, AttributeError):
        logger.warning("job_message_invalid")
        return None
    runner: JobRunner | None = getattr(broker.state, "job_runner", None)
    if runner is None:
        raise RuntimeError("job runner is not started")
    return await runner.run(institution, job)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def _start_jobs(state: TaskiqState) -> None:
    settings = get_settings()
    db = create_database(
        settings.database_url(),
        pool_size=settings.postgres_pool_size,
        max_overflow=settings.postgres_max_overflow,
        statement_timeout_ms=settings.postgres_statement_timeout_ms,
    )
    state.job_db = db
    state.job_runner = JobRunner(db, system_clock, STAGE_HANDLERS, run_policy(settings))
    state.job_recovery = asyncio.create_task(
        recovery_loop(
            db,
            system_clock,
            TaskiqJobQueue(),
            every=timedelta(seconds=settings.job_recovery_interval_seconds),
            idle=timedelta(seconds=settings.job_idle_requeue_seconds),
        )
    )


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def _stop_jobs(state: TaskiqState) -> None:
    recovery = getattr(state, "job_recovery", None)
    if recovery is not None:
        recovery.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await recovery
    db = getattr(state, "job_db", None)
    if db is not None:
        await db.dispose()
