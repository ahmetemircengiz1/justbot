"""A bot's content version and its spelling vocabulary (ARC-032, RAG-031; decision record
2026-12-13-rag-veri-modeli).

Any change to what a bot can find (a version indexed, a document deleted, a
flagged chunk approved) locks the bot row first (`lock_bot`, before any
document, source or chunk row, so every content path takes locks in the same
order as a bot delete) and calls `content_changed` in the same transaction: the
bot's `content_version` goes up, which retires its cached answers.

The vocabulary is rebuilt apart from those transactions: `bots.vocabulary_version`
trails `content_version`, and the worker's loop rebuilds the stale ones. Many
changes in a row (a crawl indexing a thousand documents) cost one rebuild per
round, and no rebuild ever holds the bot row. Rebuilds of one bot are
serialized by a transaction-scoped advisory lock; a change that commits during
a rebuild leaves the version stale, so the next round picks it up.

The vocabulary holds the folded terms of `tsv_folded` (the `simple` text search
configuration over folded text) with the number of searchable chunks that hold
each term. An announcement that expires between two changes keeps its terms
until the next rebuild; a correction toward such a term only adds an OR term to
the query (RAG-031), so the cost is a wasted alternative, not a wrong answer.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ids import PLATFORM_INSTITUTION_ID
from app.db import Database, tenant_session, unscoped_session
from app.models import Bot
from app.models.chat import MAX_TERM_CHARS

logger = logging.getLogger(__name__)

MIN_TERM_CHARS = 3
REBUILD_EVERY = timedelta(seconds=60)
REBUILD_BATCH = 50
_LOCK_SPACE = 6001  # advisory lock namespace of vocabulary rebuilds

_CLEAR = text("DELETE FROM bot_vocabulary WHERE institution_id = :institution AND bot_id = :bot")
_REBUILD = text(
    f"""
    INSERT INTO bot_vocabulary (institution_id, bot_id, term_folded, frequency)
    SELECT :institution, :bot, term, count(*)
      FROM chunks c, LATERAL unnest(tsvector_to_array(c.tsv_folded)) AS term
     WHERE ((c.institution_id = :institution AND c.bot_id = :bot)
            -- and the platform collections the bot turned on (ING-111)
            OR (c.institution_id = '{PLATFORM_INSTITUTION_ID}'::uuid AND c.collection_id IN (
                SELECT bc.collection_id FROM bot_collections bc JOIN collections col ON col.id = bc.collection_id
                 WHERE bc.institution_id = :institution AND bc.bot_id = :bot AND col.status = 'active')))
       AND c.is_active
       AND (c.pinned OR c.expires_at IS NULL OR c.expires_at > now())
       AND char_length(term) BETWEEN {MIN_TERM_CHARS} AND {MAX_TERM_CHARS}
       AND term !~ '^[0-9]+$'
     GROUP BY term
    """
)


async def lock_bot(s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID) -> None:
    """Take the bot row first in a content-changing transaction (FOR NO KEY UPDATE: blocks a bot
    delete and other content changes of the bot, not readers or foreign key checks)."""
    await s.execute(
        select(Bot.id).where(Bot.id == bot_id, Bot.institution_id == institution_id).with_for_update(key_share=True)
    )


async def content_changed(s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID) -> None:
    await s.execute(
        update(Bot)
        .where(Bot.id == bot_id, Bot.institution_id == institution_id)
        .values(content_version=Bot.content_version + 1)
    )


async def rebuild_vocabulary(db: Database, institution_id: uuid.UUID, bot_id: uuid.UUID) -> bool:
    """Rebuild one bot's vocabulary; False when the bot is gone or already current."""
    params = {"institution": institution_id, "bot": bot_id}
    async with tenant_session(db, institution_id) as s:
        await s.execute(
            text("SELECT pg_advisory_xact_lock(:space, hashtext(:key))"), {"space": _LOCK_SPACE, "key": str(bot_id)}
        )
        row = (
            await s.execute(
                select(Bot.content_version, Bot.vocabulary_version).where(
                    Bot.id == bot_id, Bot.institution_id == institution_id
                )
            )
        ).one_or_none()
        if row is None or row.content_version == row.vocabulary_version:
            return False
        await s.execute(_CLEAR, params)
        await s.execute(_REBUILD, params)
        # The version read above: a change committed meanwhile leaves the bot stale for the next round.
        await s.execute(
            update(Bot)
            .where(Bot.id == bot_id, Bot.institution_id == institution_id)
            .values(vocabulary_version=row.content_version)
        )
    return True


async def rebuild_stale(db: Database, *, limit: int = REBUILD_BATCH) -> int:
    async with unscoped_session(db) as s:
        stale = (
            await s.execute(text("SELECT institution_id, bot_id FROM stale_vocabularies(:limit)"), {"limit": limit})
        ).all()
    rebuilt = 0
    for institution_id, bot_id in stale:
        try:
            rebuilt += await rebuild_vocabulary(db, institution_id, bot_id)
        except Exception:  # one bot must not stop the others
            logger.exception("vocabulary_rebuild_failed")
    return rebuilt


async def vocabulary_loop(db: Database, *, every: timedelta = REBUILD_EVERY) -> None:
    while True:
        try:
            await rebuild_stale(db)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("vocabulary_loop_failed")
        await asyncio.sleep(every.total_seconds())
