"""Daily cleanups of Spec 07 section 8 (#163): expired sessions and invites, finished jobs.

Both are idempotent (they delete by age only) and bounded per call. Finished jobs (done or
failed) are kept `JOB_AGE` for the panel's history; a job a publish-gate run or a crawl target
still points at is kept with it.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta

from sqlalchemy import delete, func, select, text

from app.db import Database, tenant_session, unscoped_session
from app.models.content import GateRun, Job
from app.models.crawl import CrawlTarget

logger = logging.getLogger(__name__)

BATCH = 1000
JOB_AGE = timedelta(days=90)
_INSTITUTIONS = text("SELECT institution_id FROM usage_institutions()")
_IDENTITY = text("SELECT purge_expired_identity(:limit)")


async def purge_identity(db: Database, *, batch: int = BATCH) -> int:
    """Sessions and invites 30 days past their expiry (migration 032); returns how many."""
    total = 0
    while True:
        async with unscoped_session(db) as s:
            gone = int((await s.execute(_IDENTITY, {"limit": batch})).scalar_one())
        total += gone
        if gone < batch:
            break
    if total:
        logger.info("identity_cleanup_purged rows=%d", total)
    return total


async def purge_institution_jobs(db: Database, institution_id: uuid.UUID, *, batch: int = BATCH) -> int:
    total = 0
    while True:
        async with tenant_session(db, institution_id) as s:
            due = (
                select(Job.id)
                .where(
                    Job.institution_id == institution_id,
                    Job.state.in_(("done", "failed")),
                    Job.finished_at < func.now() - JOB_AGE,
                    ~select(GateRun.id).where(GateRun.job_id == Job.id).exists(),
                    ~select(CrawlTarget.id).where(CrawlTarget.last_job_id == Job.id).exists(),
                )
                .limit(batch)
                .scalar_subquery()
            )
            gone = len(
                (
                    await s.execute(
                        delete(Job).where(Job.institution_id == institution_id, Job.id.in_(due)).returning(Job.id)
                    )
                ).all()
            )
        total += gone
        if gone < batch:
            return total


async def purge_finished_jobs(db: Database, *, batch: int = BATCH) -> int:
    async with unscoped_session(db) as s:
        institutions = list((await s.execute(_INSTITUTIONS)).scalars())
    total, failed = 0, 0
    for institution_id in institutions:
        try:
            total += await purge_institution_jobs(db, institution_id, batch=batch)
        except Exception as error:  # noqa: BLE001 - one institution never stops the others
            failed += 1
            logger.warning("job_cleanup_failed institution_id=%s error=%s", institution_id, type(error).__name__)
    if failed:
        raise RuntimeError(f"job cleanup failed for {failed} institutions")
    if total:
        logger.info("job_cleanup_purged jobs=%d", total)
    return total
