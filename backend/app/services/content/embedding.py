"""Embedding stage of ingestion (ING-050 to ING-053).

`EmbeddingPipeline.embed` turns chunks into document vectors:

- **Dedupe (ING-053):** chunks are keyed by `content_sha` (context header and
  text). A sha is embedded once per call, and a sha already stored with the
  same `embedding_model` label is reused instead of embedded again
  (`stored_embeddings`, inside the institution's tenant session).
- **Batches:** at most the provider's `max_batch` texts and
  `max_batch_tokens` estimated tokens per call (a longer text goes alone).
- **Rate (ING-051):** two token buckets, requests and tokens per minute, so a
  worker stays under the provider's limits instead of hammering it into 429s.
  They are per process; the configured rates are each worker's share.
- **Retries:** retryable provider errors (timeout, rate limit, unavailable)
  back off exponentially with jitter, honouring `Retry-After`. Our own budget
  refusing the call (`quota`), or a rate limit that outlasts every attempt,
  fails the job with `embedding_quota`; other errors propagate to the job
  runner, which retries the job and finally fails it as `internal`.
- **Checks:** every vector must have `dim` components and unit length.
- **Progress:** an optional callback after each batch (embedded, total).

The text embedded is the chunk's searchable text (context header and body,
ING-036). Institution content is not masked (ING-054: only end-user input is).
"""

from __future__ import annotations

import asyncio
import math
import random
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import Chunk
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EmbeddingProvider, EmbeddingTask, Vector
from app.services.limits.quota import LedgerUnavailable
from app.services.content.chunking import count_tokens
from app.services.content.job_states import JobFailure

UNIT_TOLERANCE = 1e-6
LOOKUP_BATCH = 1_000
MAX_LABEL = 80  # chunks.embedding_model


def policy_from(settings: Settings) -> EmbedPolicy:
    return EmbedPolicy(
        requests_per_minute=settings.embedding_requests_per_minute,
        tokens_per_minute=settings.embedding_tokens_per_minute,
        max_batch_tokens=settings.embedding_batch_tokens,
    )


def embedding_label(provider: EmbeddingProvider) -> str:
    """`embedding_model` value: the exact model id and the dimension (ING-052)."""
    label = f"{provider.model_id}@{provider.dim}"
    if len(label) > MAX_LABEL:
        raise ValueError("embedding model label too long")
    return label


@dataclass(frozen=True)
class EmbedItem:
    content_sha: str
    text: str  # the chunk's searchable text


@dataclass(frozen=True)
class EmbedPolicy:
    requests_per_minute: int
    tokens_per_minute: int
    max_batch_tokens: int
    max_attempts: int = 5
    backoff_base_s: float = 1.0
    backoff_max_s: float = 60.0

    def __post_init__(self) -> None:
        if min(self.requests_per_minute, self.tokens_per_minute, self.max_batch_tokens, self.max_attempts) < 1:
            raise ValueError("embedding limits must be positive")
        if not 0 < self.backoff_base_s <= self.backoff_max_s:
            raise ValueError("backoff out of range")


class TokenBucket:
    """`rate` units per second, bursts up to `capacity`. A request larger than the capacity
    waits for a full bucket and then takes it all (it would otherwise wait forever)."""

    def __init__(
        self,
        rate: float,
        capacity: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate <= 0 or capacity <= 0:
            raise ValueError("bucket rate and capacity must be positive")
        self._rate = rate
        self._capacity = capacity
        self._level = capacity
        self._monotonic = monotonic
        self._sleep = sleep
        self._stamp = monotonic()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = self._monotonic()
        self._level = min(self._capacity, self._level + (now - self._stamp) * self._rate)
        self._stamp = now

    def try_take(self, amount: float, *, keep: float = 0.0) -> bool:
        """Take `amount` now if the bucket holds it and still holds `keep` after; never waits (a
        question cannot queue)."""
        self._refill()
        if self._level - amount < keep:
            return False
        self._level -= amount
        return True

    def give_back(self, amount: float) -> None:
        """Return what `try_take` took for work that then did not happen (never above capacity)."""
        self._refill()
        self._level = min(self._capacity, self._level + amount)

    async def take(self, amount: float) -> None:
        amount = min(amount, self._capacity)
        async with self._lock:
            self._refill()
            while self._level < amount:
                await self._sleep((amount - self._level) / self._rate)
                self._refill()
            self._level -= amount


def _batches(items: Sequence[EmbedItem], max_items: int, max_tokens: int) -> list[list[tuple[EmbedItem, int]]]:
    batches: list[list[tuple[EmbedItem, int]]] = []
    current: list[tuple[EmbedItem, int]] = []
    tokens = 0
    for item in items:
        cost = max(1, count_tokens(item.text))
        if current and (len(current) >= max_items or tokens + cost > max_tokens):
            batches.append(current)
            current, tokens = [], 0
        current.append((item, cost))
        tokens += cost
    if current:
        batches.append(current)
    return batches


def _check(vectors: list[Vector], expected: int, dim: int) -> None:
    if len(vectors) != expected:
        raise ProviderError(ProviderErrorKind.UNAVAILABLE, "embedding", "vector count mismatch")
    for vector in vectors:
        if len(vector) != dim or not all(math.isfinite(v) for v in vector):
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, "embedding", "vector shape")
        if abs(math.fsum(v * v for v in vector) - 1.0) > UNIT_TOLERANCE:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, "embedding", "vector not normalized")


Progress = Callable[[int, int], Awaitable[None]]


class EmbeddingPipeline:
    def __init__(
        self,
        provider: EmbeddingProvider,
        policy: EmbedPolicy,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._provider = provider
        self._policy = policy
        self._sleep = sleep
        self._jitter = jitter
        self.label = embedding_label(provider)
        self._requests = TokenBucket(
            policy.requests_per_minute / 60, policy.requests_per_minute, monotonic=monotonic, sleep=sleep
        )
        self._tokens = TokenBucket(policy.tokens_per_minute / 60, policy.tokens_per_minute, monotonic=monotonic, sleep=sleep)

    async def embed(
        self,
        items: Iterable[EmbedItem],
        *,
        known: Mapping[str, Vector] | None = None,
        progress: Progress | None = None,
    ) -> dict[str, Vector]:
        """A vector for every distinct `content_sha` of `items`; `known` vectors (stored with this
        pipeline's label) are reused, everything else is embedded once."""
        unique: dict[str, EmbedItem] = {}
        for item in items:
            unique.setdefault(item.content_sha, item)
        known = known or {}
        result: dict[str, Vector] = {sha: known[sha] for sha in unique if sha in known}
        todo = [item for sha, item in unique.items() if sha not in result]
        total = len(unique)
        if progress is not None:
            await progress(len(result), total)
        for batch in _batches(todo, self._provider.max_batch, self._policy.max_batch_tokens):
            await self._requests.take(1)
            await self._tokens.take(sum(cost for _, cost in batch))
            vectors = await self._call([item.text for item, _ in batch])
            for (item, _), vector in zip(batch, vectors, strict=True):
                result[item.content_sha] = vector
            if progress is not None:
                await progress(len(result), total)
        return result

    async def _call(self, texts: list[str]) -> list[Vector]:
        policy = self._policy
        for attempt in range(1, policy.max_attempts + 1):
            try:
                vectors = await self._provider.embed(texts, EmbeddingTask.DOCUMENT)
                _check(vectors, len(texts), self._provider.dim)
                return vectors
            except ProviderError as error:
                ledger_away = isinstance(error, LedgerUnavailable)
                if error.kind == ProviderErrorKind.QUOTA and not ledger_away:
                    raise JobFailure("embedding_quota") from None
                # The ledger briefly away is waited out here, like a provider hiccup, so the
                # batches already embedded are kept; past the last attempt the job retries.
                if not error.retryable and not ledger_away:
                    raise
                if attempt == policy.max_attempts:
                    if error.kind == ProviderErrorKind.RATE_LIMITED:
                        raise JobFailure("embedding_quota") from None
                    raise
                backoff = min(policy.backoff_max_s, policy.backoff_base_s * 2 ** (attempt - 1))
                delay = backoff * (0.5 + self._jitter() / 2)  # jitter in [backoff/2, backoff]
                await self._sleep(max(delay, error.retry_after_s or 0.0))
        raise AssertionError("unreachable")  # pragma: no cover


async def stored_embeddings(
    session: AsyncSession, institution_id: uuid.UUID, shas: Iterable[str], label: str
) -> dict[str, Vector]:
    """Vectors already stored in the institution under the same model label (ING-053). Runs in the
    institution's tenant session; the explicit filter keeps it scoped even without RLS."""
    wanted = sorted(set(shas))
    found: dict[str, Vector] = {}
    for start in range(0, len(wanted), LOOKUP_BATCH):
        part = wanted[start : start + LOOKUP_BATCH]
        rows = await session.execute(
            select(Chunk.content_sha, Chunk.embedding)
            .where(
                Chunk.institution_id == institution_id,
                Chunk.content_sha.in_(part),
                Chunk.embedding_model == label,
                Chunk.embedding.is_not(None),
            )
        )
        for sha, vector in rows:
            found[sha] = tuple(float(v) for v in vector)  # pgvector gives float32
    return found
