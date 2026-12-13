"""Rerank with a time budget (RAG-040, RAG-041).

The fused candidates (at most 20) are scored by the `Reranker` port on (question, context header
+ chunk text) pairs; the first `top_k` go on (bot setting 4..10, default 6). The reranker has
400 ms: past it, or when the service is down, busy or answers nonsense, the fusion order is kept
and the result says `rerank_skipped`. The user never sees an error from this step.

Precondition (SEC-030): the question is already masked; it leaves the process here, to the
reranker service. At most 20 candidates are sent (RAG-040), whatever the fusion limit is.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.providers.reranker import RerankCandidate, Reranker
from app.services.rag.query import PreparedQuery
from app.services.rag.retrieval import Candidate

logger = logging.getLogger(__name__)

MAX_CANDIDATES = 20  # RAG-040; the service refuses more than 32
MIN_TOP_K = 4
MAX_TOP_K = 10


@dataclass(frozen=True)
class RerankSettings:
    """Starting values of Spec 03 section 5; `rerank_settings(settings)` reads them from the config."""

    timeout_ms: int = 400
    top_k: int = 6


def rerank_settings(settings) -> RerankSettings:
    return RerankSettings(timeout_ms=settings.rerank_timeout_ms, top_k=settings.rerank_top_k)


def top_k_for(bot_settings: Mapping[str, Any] | None, default: int) -> int:
    """The bot's `top_k` within 4..10 (ARC-042); anything else falls back to the platform default."""
    value = (bot_settings or {}).get("top_k")
    if isinstance(value, int) and not isinstance(value, bool) and MIN_TOP_K <= value <= MAX_TOP_K:
        return value
    return default


@dataclass
class RerankResult:
    candidates: list[Candidate]
    scores: dict[uuid.UUID, float] = field(default_factory=dict)  # empty when skipped
    skipped: bool = False
    flags: list[str] = field(default_factory=list)
    ms: int = 0


def passage(candidate: Candidate) -> str:
    return f"{candidate.context_header}\n{candidate.text}" if candidate.context_header else candidate.text


async def rerank(
    reranker: Reranker | None,
    query: PreparedQuery,
    candidates: Sequence[Candidate],
    *,
    top_k: int,
    timeout_ms: int,
) -> RerankResult:
    started = time.perf_counter()
    candidates = list(candidates[:MAX_CANDIDATES])
    if not candidates:
        return RerankResult(candidates=[])
    fallback = RerankResult(candidates=list(candidates[:top_k]), skipped=True, flags=["rerank_skipped"])
    if reranker is None:
        return fallback
    by_id = {str(c.chunk_id): c for c in candidates}
    try:
        scored = await asyncio.wait_for(
            reranker.rerank(query.text, [RerankCandidate(key, passage(c)) for key, c in by_id.items()]),
            timeout_ms / 1000,
        )
    except Exception as error:  # timeout, service down or busy: the fusion order answers
        logger.warning("rerank_skipped error=%s", type(error).__name__)
        fallback.ms = _ms(started)
        return fallback
    # Every candidate scored exactly once with a real number, or the answer is not used at all.
    if sorted(s.id for s in scored) != sorted(by_id) or not all(math.isfinite(s.score) for s in scored):
        logger.warning("rerank_skipped error=incomplete")
        fallback.ms = _ms(started)
        return fallback
    ranked = sorted(scored, key=lambda s: -s.score)  # stable: the port's tie order stays
    chosen = ranked[:top_k]
    return RerankResult(
        candidates=[by_id[s.id] for s in chosen],
        scores={by_id[s.id].chunk_id: s.score for s in scored},
        ms=_ms(started),
    )


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
