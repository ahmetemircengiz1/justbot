"""Conversation retention (SEC-132, issue #163): conversations past `expires_at` are deleted with
their messages, traces and ratings (by cascade, migrations 013 and 019); a knowledge gap left
without questions goes with them (its trigger, migration 022). Aggregate usage stays in
`usage_daily`, which holds no personal data.

Each institution is purged in its own tenant session, in bounded batches; a conversation is
kept for `GRACE` past its expiry, so an answer that was still being written when it expired is
never cut from under its writer. Deleting what is already gone deletes nothing: idempotent.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta

from sqlalchemy import delete, func, select, text

from app.db import Database, tenant_session, unscoped_session
from app.models.chat import Conversation

logger = logging.getLogger(__name__)

BATCH = 500
GRACE = timedelta(hours=1)
# The institutions that can hold conversations (active and suspended), ids only (migration 031).
_INSTITUTIONS = text("SELECT institution_id FROM usage_institutions()")


async def purge_institution(db: Database, institution_id: uuid.UUID, *, batch: int = BATCH) -> int:
    """Delete the institution's expired conversations; returns how many."""
    total = 0
    while True:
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


async def purge_expired(db: Database, *, batch: int = BATCH) -> int:
    """One pass over every institution; returns the conversations deleted."""
    async with unscoped_session(db) as s:
        institutions = list((await s.execute(_INSTITUTIONS)).scalars())
    total, failed = 0, 0
    for institution_id in institutions:
        try:
            total += await purge_institution(db, institution_id, batch=batch)
        except Exception as error:  # noqa: BLE001 - one institution never stops the others
            failed += 1
            logger.warning("conversation_retention_failed institution_id=%s error=%s", institution_id, type(error).__name__)
    if failed:
        raise RuntimeError(f"retention purge failed for {failed} institutions")  # the run is recorded as failed
    if total:
        logger.info("conversation_retention_purged conversations=%d", total)
    return total
