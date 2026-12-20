"""A bot's profile vector (RAG-110): what its questions are compared with to route one to it.

The profile is the normalized mean of the description's embedding, each sample question's, and
the normalized centroid of the bot's searchable passages. It follows the content version and the
two texts; `ProfileBuilder` rebuilds what is behind in the worker, apart from the content
transactions (as the vocabulary is), and books its embeddings on the institution's budget.

No transaction is open while the provider is called: the bot is read, embedded, then read again
under a lock, and a profile whose inputs changed meanwhile is dropped (the next round builds it).
A bot with nothing to describe it has no vector: it is never routed to, only chosen.
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Database, tenant_session, unscoped_session
from app.models import Bot, Chunk, Institution
from app.providers.base import ProviderError
from app.providers.embedding import EmbeddingProvider, EmbeddingTask, Vector, l2_normalize
from app.services.content.embedding import embedding_label
from app.services.limits.quota import QuotaExhausted, QuotaScope, metered

logger = logging.getLogger(__name__)

REBUILD_EVERY = timedelta(seconds=60)
REBUILD_BATCH = 1000
# One worker builds a bot at a time; a failed build keeps the lease, so a bot whose embedding is
# refused (budget, outage) is tried again after it, not every round.
LEASE = timedelta(minutes=5)
_LEASE_KEY = "bot_profile:{}"
# Passages past their date are not searched, so they neither describe a bot nor hold it back.
_UNEXPIRED = or_(Chunk.pinned.is_(True), Chunk.expires_at.is_(None), Chunk.expires_at > func.now())


def combine(vectors: Sequence[Sequence[float]]) -> Vector | None:
    """The normalized mean of unit vectors, the same in any order; None for nothing to average or
    for vectors that cancel out (a direction left by rounding alone would be noise)."""
    if not vectors:
        return None
    mean = [math.fsum(column) / len(vectors) for column in zip(*vectors, strict=True)]
    if math.sqrt(math.fsum(v * v for v in mean)) < 1e-6:
        return None
    return l2_normalize(mean)


def profile_texts(description: str, questions: Sequence[str]) -> tuple[str | None, list[str]]:
    return description.strip() or None, [q.strip() for q in questions if q.strip()]


class ProfileBuilder:
    def __init__(self, db: Database, embedding: EmbeddingProvider, redis: Redis | None = None) -> None:
        self._db = db
        self._embedding = embedding
        self._redis = redis
        self._label = embedding_label(embedding)

    async def run_once(self, *, limit: int = REBUILD_BATCH) -> int:
        async with unscoped_session(self._db) as s:
            stale = (
                await s.execute(
                    text("SELECT institution_id, bot_id FROM stale_bot_profiles(:limit, :model)"),
                    {"limit": limit, "model": self._label},
                )
            ).all()
        built = 0
        for institution_id, bot_id in stale:
            try:
                if not await self._lease(bot_id):
                    continue
                built += await self.build(institution_id, bot_id)
                await self._release(bot_id)
            except (ProviderError, QuotaExhausted) as error:
                logger.warning("bot_profile_embedding_failed bot_id=%s error=%s", bot_id, type(error).__name__)
            except Exception:  # one bot must not stop the others
                logger.exception("bot_profile_build_failed bot_id=%s", bot_id)
        return built

    async def _lease(self, bot_id: uuid.UUID) -> bool:
        if self._redis is None:
            return True
        ttl = int(LEASE.total_seconds() * 1000)
        return bool(await self._redis.set(_LEASE_KEY.format(bot_id), "1", nx=True, px=ttl))

    async def _release(self, bot_id: uuid.UUID) -> None:
        if self._redis is not None:
            await self._redis.delete(_LEASE_KEY.format(bot_id))

    async def build(self, institution_id: uuid.UUID, bot_id: uuid.UUID) -> bool:
        """Build one bot's profile; False when it is gone, current, changed meanwhile, or holds
        passages of another embedding model."""
        async with tenant_session(self._db, institution_id) as s:
            row = await self._read(s, institution_id, bot_id)
            if row is None or (row.profile_version == row.content_version and row.profile_model == self._label):
                return False
            # Passages another model embedded are not comparable yet: a profile without them would
            # count as this bot's whole. Until they are embedded again it has none (an older one
            # would no longer follow its content), and its widget asks instead of routing. Another
            # model's profile is left while it is current: servers still on that model use it.
            waiting = await s.scalar(
                select(Chunk.id)
                .where(
                    Chunk.institution_id == institution_id,
                    Chunk.bot_id == bot_id,
                    Chunk.is_active.is_(True),
                    _UNEXPIRED,
                    Chunk.embedding_model != self._label,
                )
                .limit(1)
            )
            if waiting is not None:
                await s.execute(
                    update(Bot)
                    .where(
                        Bot.id == bot_id,
                        Bot.institution_id == institution_id,
                        or_(Bot.profile_model == self._label, Bot.profile_version.is_distinct_from(Bot.content_version)),
                    )
                    .values(profile_embedding=None, profile_model=None, profile_version=None)
                )
                logger.warning("bot_profile_waiting bot_id=%s reason=old_embeddings", bot_id)
                return False
            budget = await s.scalar(select(Institution.monthly_token_budget).where(Institution.id == institution_id))
            centroid = await s.scalar(
                select(func.avg(Chunk.embedding, type_=Chunk.embedding.type)).where(
                    Chunk.institution_id == institution_id,
                    Chunk.bot_id == bot_id,
                    Chunk.is_active.is_(True),
                    _UNEXPIRED,
                    Chunk.embedding_model == self._label,
                )
            )
        description, questions = profile_texts(row.description, row.sample_questions or [])
        scope = QuotaScope(
            institution_id=str(institution_id),
            bot_id=str(bot_id),
            institution_monthly=int(budget or 0),
            bot_settings=dict(row.settings or {}),
        )
        vectors: list[Sequence[float]] = []
        with metered(scope):
            if description is not None:
                vectors += await self._embedding.embed([description], EmbeddingTask.DOCUMENT)
            if questions:  # compared with questions, so embedded as one
                vectors += await self._embedding.embed(questions, EmbeddingTask.QUERY)
        if centroid is not None:
            passages = combine([[float(v) for v in centroid]])
            if passages is not None:
                vectors.append(passages)
        profile = combine(vectors)
        async with tenant_session(self._db, institution_id) as s:
            now = await self._read(s, institution_id, bot_id, lock=True)
            if now is None or _inputs(now) != _inputs(row):
                return False
            await s.execute(
                update(Bot)
                .where(Bot.id == bot_id, Bot.institution_id == institution_id)
                .values(
                    profile_embedding=None if profile is None else list(profile),
                    profile_model=self._label,
                    profile_version=row.content_version,
                )
            )
        return True

    @staticmethod
    async def _read(s: AsyncSession, institution_id: uuid.UUID, bot_id: uuid.UUID, *, lock: bool = False) -> Any:
        query = select(
            Bot.content_version, Bot.profile_version, Bot.profile_model, Bot.description, Bot.sample_questions, Bot.settings
        ).where(Bot.id == bot_id, Bot.institution_id == institution_id)
        return (await s.execute(query.with_for_update(key_share=True) if lock else query)).one_or_none()


def _inputs(row: Any) -> tuple[Any, ...]:
    return row.content_version, row.description, tuple(row.sample_questions or [])


async def profile_loop(builder: ProfileBuilder, *, every: timedelta = REBUILD_EVERY) -> None:
    while True:
        try:
            await builder.run_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("bot_profile_loop_failed")
        await asyncio.sleep(every.total_seconds())
