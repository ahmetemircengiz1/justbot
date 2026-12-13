"""Semantic answer cache (RAG-070...RAG-074).

The key is the scope (bot, the bot's content version, prompt version, pipeline
(the answer's length class), LLM model, embedding model, language) plus the embedding of the masked,
standalone question; the nearest row in the scope is a hit when its cosine
similarity is at least the threshold (0.95, calibrated in Spec 06).

- Only clean answers enter (RAG-071): not a refusal, grounded, not cut,
  no PII found by masking, and a question that did not lean on the
  conversation (no condensing was needed).
- A content change raises `content_version`, so older rows no longer match
  (RAG-072); rows are deleted after their expiry by `purge_expired`.
- Rows are tenant rows under RLS and every query also filters the
  institution and the bot: no cache is shared across tenants or bots
  (RAG-074). A hit still counts toward the user's question limit but not
  toward the token budget (RAG-073); the caller does both.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import Database, unscoped_session
from app.models.chat import LANGUAGES, AnswerCache
from app.models.content import EMBEDDING_DIMENSIONS

logger = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 2000
MAX_ANSWER_CHARS = 8000
# Column widths of the scope (migration 014): a scope that does not fit is skipped, never an
# error inside the caller's transaction.
MAX_CITATIONS_BYTES = 32_000
_SCOPE_LIMITS = {"prompt_version": 40, "pipeline": 16, "model_id": 80, "embedding_model": 80}
PURGE_BATCH = 1000
PURGE_EVERY = timedelta(hours=1)


@dataclass(frozen=True)
class CacheScope:
    institution_id: uuid.UUID
    bot_id: uuid.UUID
    content_version: int
    prompt_version: str
    pipeline: str  # j1 (short) or the full pipeline: one question gets different answers
    model_id: str
    embedding_model: str
    lang: str


@dataclass(frozen=True)
class CacheSettings:
    threshold: float = 0.95
    ttl: timedelta = timedelta(days=7)


def cache_settings(settings: Settings) -> CacheSettings:
    return CacheSettings(settings.semantic_cache_threshold, timedelta(days=settings.semantic_cache_ttl_days))


@dataclass(frozen=True)
class CacheHit:
    entry_id: uuid.UUID
    question_masked: str
    answer_text: str
    citations: list[dict[str, Any]]
    similarity: float


def may_cache(
    *, refused: bool, grounded: bool, truncated: bool, pii_found: bool, depends_on_history: bool
) -> bool:
    """RAG-071: only an answer that any later asker of the same question may see as is."""
    return grounded and not (refused or truncated or pii_found or depends_on_history)


def usable_vector(vector: Sequence[float]) -> list[float] | None:
    """The vector as floats if it has the stored dimension, finite values and a length; else None."""
    if len(vector) != EMBEDDING_DIMENSIONS:
        return None
    values = [float(v) for v in vector]
    if not all(math.isfinite(v) for v in values) or not any(values):
        return None  # a zero vector has no direction: cosine is undefined
    return values


def _in_scope(scope: CacheScope):
    return (
        AnswerCache.institution_id == scope.institution_id,
        AnswerCache.bot_id == scope.bot_id,
        AnswerCache.content_version == scope.content_version,
        AnswerCache.prompt_version == scope.prompt_version,
        AnswerCache.pipeline == scope.pipeline,
        AnswerCache.model_id == scope.model_id,
        AnswerCache.embedding_model == scope.embedding_model,
        AnswerCache.language == scope.lang,
    )


async def lookup(
    session: AsyncSession, scope: CacheScope, vector: Sequence[float], now: datetime, settings: CacheSettings
) -> CacheHit | None:
    """The nearest live answer in the scope if it is close enough. `session` is a tenant session."""
    values = usable_vector(vector)
    if values is None:
        return None
    distance = AnswerCache.embedding.cosine_distance(values)
    row = (
        await session.execute(
            select(
                AnswerCache.id,
                AnswerCache.question_masked,
                AnswerCache.answer_text,
                AnswerCache.citations,
                (1.0 - distance).label("similarity"),
            )
            .where(*_in_scope(scope), AnswerCache.expires_at > now)
            .order_by(distance, AnswerCache.created_at.desc())
            .limit(1)
        )
    ).one_or_none()
    if row is None or row.similarity is None or not row.similarity >= settings.threshold:
        return None
    citations = row.citations if isinstance(row.citations, list) else []
    return CacheHit(row.id, row.question_masked, row.answer_text, citations, float(row.similarity))


async def store(
    session: AsyncSession,
    scope: CacheScope,
    question_masked: str,
    vector: Sequence[float],
    answer_text: str,
    citations: list[dict[str, Any]],
    now: datetime,
    settings: CacheSettings,
    *,
    not_after: datetime | None = None,
) -> bool:
    """Keep one answer; False (nothing written) if it does not fit the table, would outlive
    `not_after` at once, or a close enough answer is already kept. The caller checks `may_cache`
    first, and passes as `not_after` the earliest expiry of a cited announcement: the answer
    leaves the cache when its source leaves search. `session` is a tenant session.

    Stores of one scope take a transaction lock first, so a burst of the same question keeps
    one row, not one per request."""
    values = usable_vector(vector)
    if values is None or not question_masked.strip() or not answer_text.strip():
        return False
    if len(question_masked) > MAX_QUESTION_CHARS or len(answer_text) > MAX_ANSWER_CHARS:
        logger.info("answer_cache_skipped reason=too_long bot_id=%s", scope.bot_id)
        return False
    if not _scope_fits(scope) or "\x00" in question_masked + answer_text:
        logger.info("answer_cache_skipped reason=unfit_scope bot_id=%s", scope.bot_id)
        return False
    if not _citations_fit(citations):
        logger.info("answer_cache_skipped reason=unfit_citations bot_id=%s", scope.bot_id)
        return False
    expires_at = now + settings.ttl if not_after is None else min(now + settings.ttl, not_after)
    if expires_at <= now:
        return False
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _scope_lock_key(scope)})
    if await lookup(session, scope, values, now, settings) is not None:
        logger.info("answer_cache_skipped reason=duplicate bot_id=%s", scope.bot_id)
        return False
    await session.execute(
        insert(AnswerCache).values(
            id=uuid.uuid4(),
            institution_id=scope.institution_id,
            bot_id=scope.bot_id,
            content_version=scope.content_version,
            prompt_version=scope.prompt_version,
            pipeline=scope.pipeline,
            model_id=scope.model_id,
            embedding_model=scope.embedding_model,
            language=scope.lang,
            question_masked=question_masked,
            embedding=values,
            answer_text=answer_text,
            citations=citations,
            created_at=now,
            expires_at=expires_at,
        )
    )
    return True


def _citations_fit(citations: object) -> bool:
    """A JSON list Postgres takes as jsonb: plain JSON values, no NUL (jsonb rejects \\u0000),
    bounded in size."""
    if not isinstance(citations, list):
        return False
    try:
        encoded = json.dumps(citations, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return "\\u0000" not in encoded and "\x00" not in encoded and len(encoded.encode()) <= MAX_CITATIONS_BYTES


def _scope_fits(scope: CacheScope) -> bool:
    if scope.lang not in LANGUAGES or scope.content_version < 0:
        return False
    return all(
        0 < len(getattr(scope, name)) <= limit and "\x00" not in getattr(scope, name)
        for name, limit in _SCOPE_LIMITS.items()
    )


def _scope_lock_key(scope: CacheScope) -> int:
    """A signed 64-bit advisory lock key for one cache scope."""
    parts = (scope.institution_id, scope.bot_id, scope.content_version, scope.prompt_version, scope.pipeline,
             scope.model_id, scope.embedding_model, scope.lang)
    digest = hashlib.blake2b("\x1f".join(map(str, parts)).encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


async def purge_expired(db: Database, *, limit: int = PURGE_BATCH) -> int:
    """Delete one batch of expired rows of every tenant (RAG-072); returns how many."""
    async with unscoped_session(db) as s:
        return int((await s.execute(text("SELECT purge_answer_cache(:limit)"), {"limit": limit})).scalar_one())


async def purge_loop(db: Database, *, every: timedelta = PURGE_EVERY) -> None:
    while True:
        try:
            while await purge_expired(db) >= PURGE_BATCH:
                pass  # a backlog: keep going in batches
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("answer_cache_purge_failed")
        await asyncio.sleep(every.total_seconds())
