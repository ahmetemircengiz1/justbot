"""A bot's content version and spelling vocabulary move together (ARC-032, RAG-031).

Any change to what a bot can find (a version indexed, a document deleted, a
flagged chunk approved) calls `content_changed` inside the same transaction:
the bot's `content_version` goes up, which retires its cached answers, and its
vocabulary is rebuilt from the searchable chunks. The UPDATE on the bot row
comes first, so two such transactions on one bot run one after the other and
never interleave their rebuilds.

The vocabulary holds the folded terms of `tsv_folded` (the `simple` text
search configuration over folded text) with the number of searchable chunks
that hold each term; the typo tolerance looks up near terms in it.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Bot
from app.models.chat import MAX_TERM_CHARS

MIN_TERM_CHARS = 3

_CLEAR = text("DELETE FROM bot_vocabulary WHERE institution_id = :institution AND bot_id = :bot")
_REBUILD = text(
    f"""
    INSERT INTO bot_vocabulary (institution_id, bot_id, term_folded, frequency)
    SELECT :institution, :bot, term, count(*)
      FROM chunks c, LATERAL unnest(tsvector_to_array(c.tsv_folded)) AS term
     WHERE c.institution_id = :institution AND c.bot_id = :bot AND c.is_active
       AND char_length(term) BETWEEN {MIN_TERM_CHARS} AND {MAX_TERM_CHARS}
       AND term !~ '^[0-9]+$'
     GROUP BY term
    """
)


async def content_changed(s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID) -> None:
    await s.execute(
        update(Bot)
        .where(Bot.id == bot_id, Bot.institution_id == institution_id)
        .values(content_version=Bot.content_version + 1)
    )
    params = {"institution": institution_id, "bot": bot_id}
    await s.execute(_CLEAR, params)
    await s.execute(_REBUILD, params)
