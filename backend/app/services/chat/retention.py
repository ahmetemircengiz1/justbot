"""Conversation retention (SEC-132, issue #163): conversations past `expires_at` are deleted with
their messages, traces and ratings (by cascade, migrations 013 and 019); a knowledge gap left
without questions goes with them (its trigger, migration 022). Aggregate usage stays in
`usage_daily`, which holds no personal data.

Each institution is purged in its own tenant session, in bounded batches, in a new random order
each pass; a pass stops on its own at its `budget` (within the job's limit) and counts as done,
so a backlog after an outage is worked down hour by hour without failed runs; a conversation is
kept for `GRACE` past its expiry, so an answer that was still being written when it expired is
never cut from under its writer. Deleting what is already gone deletes nothing: idempotent.
"""

from __future__ import annotations

import logging
import random
import time
import uuid
from datetime import timedelta

from sqlalchemy import delete, func, select, text

from app.db import Database, tenant_session, unscoped_session
from app.models.chat import Conversation
from app.services.ops.schedule import Partial

logger = logging.getLogger(__name__)

BATCH = 500
GRACE = timedelta(hours=1)
BUDGET = timedelta(minutes=40)  # within the hourly job's 54-minute limit
# The institutions that can hold conversations (active and suspended), ids only (migration 031).
_INSTITUTIONS = text("SELECT institution_id FROM usage_institutions()")


async def purge_institution(
    db: Database, institution_id: uuid.UUID, *, batch: int = BATCH, deadline: float | None = None
) -> int:
    """Delete the institution's expired conversations; returns how many."""
    total = 0
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            return Partial(total)  # stopped with work maybe left
        async with tenant_session(db, institution_id) as s:
            due = (
                select(Conversation.id)
                .where(Conversation.institution_id == institution_id, Conversation.expires_at <= func.now() - GRACE)
                .order_by(Conversation.expires_at)
                .limit(batch)
                .scalar_subquery()
            )
            gone = len(
                (
                    await s.execute(
                        delete(Conversation)
                        .where(Conversation.institution_id == institution_id, Conversation.id.in_(due))
                        .returning(Conversation.id)
                    )
                ).all()
            )
        total += gone
        if gone < batch:
            return total


async def purge_expired(db: Database, *, batch: int = BATCH, budget: timedelta = BUDGET) -> int:
    """One pass over every institution (until the budget runs out); returns the conversations
    deleted."""
    async with unscoped_session(db) as s:
        institutions = list((await s.execute(_INSTITUTIONS)).scalars())
    random.shuffle(institutions)
    deadline = time.monotonic() + budget.total_seconds()
    total, failed, unfinished = 0, 0, False
    for institution_id in institutions:
        if time.monotonic() >= deadline:
            unfinished = True  # institutions left for the next pass
            break
        try:
            gone = await purge_institution(db, institution_id, batch=batch, deadline=deadline)
            total += gone
            unfinished = unfinished or isinstance(gone, Partial)
        except Exception as error:  # noqa: BLE001 - one institution never stops the others
            failed += 1
            logger.warning("conversation_retention_failed institution_id=%s error=%s", institution_id, type(error).__name__)
    # Any institution failing is a failed run, after the others were purged (SEC-132 pages).
    if failed:
        if unfinished:  # the budget ran out too: work is left beyond the failing institution
            logger.warning("conversation_retention_unfinished conversations=%d", total)
        raise RuntimeError(f"retention purge failed for {failed} institutions")
    if total:
        logger.info("conversation_retention_purged conversations=%d", total)
    # Out of budget: work may be left; the scheduler records the backlog and alerts if it lasts.
    return Partial(total) if unfinished else total
