"""Degradation helpers of the RAG pipeline (Spec 03 sections 9, 13, 14): the LLM circuit breaker,
the routing policy table, the per-conversation lock and the stage latency budget."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.errors import ProblemError

logger = logging.getLogger(__name__)

# --- circuit breaker ------------------------------------------------------------------------------

BREAKER_WINDOW_S = 60.0
BREAKER_ERROR_RATE = 0.5
BREAKER_MIN_CALLS = 4  # one failed call of a quiet minute is no outage
BREAKER_MAX_SAMPLES = 10_000  # bounded memory under any load


class CircuitBreaker:
    """Spec 03 section 13: open while more than half of the LLM calls of the last 60 seconds
    failed (and at least `min_calls` were made). While open no call is made, so no new samples
    come in: the old ones age out of the window and the breaker closes by itself."""

    def __init__(
        self,
        *,
        window_s: float = BREAKER_WINDOW_S,
        error_rate: float = BREAKER_ERROR_RATE,
        min_calls: int = BREAKER_MIN_CALLS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_s = window_s
        self._error_rate = error_rate
        self._min_calls = min_calls
        self._clock = clock
        self._samples: deque[tuple[float, bool]] = deque(maxlen=BREAKER_MAX_SAMPLES)

    def _trim(self) -> None:
        horizon = self._clock() - self._window_s
        while self._samples and self._samples[0][0] <= horizon:
            self._samples.popleft()

    def record(self, ok: bool) -> None:
        self._samples.append((self._clock(), ok))

    def is_open(self) -> bool:
        self._trim()
        calls = len(self._samples)
        if calls < self._min_calls:
            return False
        failed = sum(1 for _, ok in self._samples if not ok)
        return failed / calls > self._error_rate


# --- routing policy (RAG-081, RAG-082) ------------------------------------------------------------

DEFAULT_PIPELINE = "j2"
ATTACK_CLASS = "i6"
MIN_CONFIDENCE = 0.5


@dataclass(frozen=True)
class RoutingPolicy:
    """i -> j, versioned. Until the offline LP result exists (Spec 06 section 9) the default table
    of RAG-081 holds. A missing or unsure class takes j2, the safe side (RAG-082).

    The LP may split a class between pipelines; `bands` turns the split into a rule on the
    classifier's confidence (EVL-070): `((0.62, "j3"), (None, "j2"))` sends i3 questions below
    0.62 to j3 and the rest to j2. Thresholds rise; the last band has none."""

    version: str = "default-v1"
    table: Mapping[str, str] = field(
        default_factory=lambda: {"i1": "j1", "i2": "j2", "i3": "j2", "i4": "j3", "i5": "j5", "i6": "j5"}
    )
    bands: Mapping[str, tuple[tuple[float | None, str], ...]] = field(default_factory=dict)

    def choose(self, query_class: str | None, confidence: float | None) -> str:
        if query_class == ATTACK_CLASS:
            return self.table.get(ATTACK_CLASS, "j5")  # the input guard's verdict needs no confidence
        if query_class is None or confidence is None or not confidence >= MIN_CONFIDENCE:
            return DEFAULT_PIPELINE
        for below, pipeline in self.bands.get(query_class, ()):
            if below is None or confidence < below:
                return pipeline
        return self.table.get(query_class, DEFAULT_PIPELINE)


# --- per-conversation lock ------------------------------------------------------------------------

LOCK_TTL_MS = 60_000  # a crashed holder frees it this long after its last renewal
LOCK_RENEW_EVERY = 3  # renewed at a third of the TTL: two renewals may fail before it lapses


_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
_RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) end return 0"


class ConversationBusy(ProblemError):
    def __init__(self) -> None:
        super().__init__(409, "conversation_busy")


class ConversationLock:
    """One question at a time per conversation: the history a question is condensed with must be
    the one before it, and two answers must not interleave. Redis down fails closed (Spec 03
    section 13): the question is refused, never answered unserialised.

    The lock is renewed while it is held, so no stage duration (a slow client, a long stream,
    serial embeddings) can outlive it; only a holder that died stops renewing, and its lock
    lapses one TTL later."""

    def __init__(self, redis: Redis, *, ttl_ms: int = LOCK_TTL_MS) -> None:
        self._redis = redis
        self._ttl_ms = ttl_ms

    async def _renew(self, key: str, token: str, holder: asyncio.Task, lost: list[bool]) -> None:
        """Renews until cancelled. A lock that is gone, or that may lapse before the next tick,
        cancels its holder: the answer stops rather than run unserialised (fail closed)."""
        loop = asyncio.get_running_loop()
        tick = self._ttl_ms / 1000 / LOCK_RENEW_EVERY
        renewed = loop.time()
        while True:
            await asyncio.sleep(tick)
            try:
                if await self._redis.eval(_RENEW, 1, key, token, self._ttl_ms):
                    renewed = loop.time()
                    continue
                logger.warning("conversation_lock_lost")
            except RedisError as error:
                logger.warning("conversation_lock_renew_failed error=%s", type(error).__name__)
                if loop.time() + tick - renewed < self._ttl_ms / 1000:
                    continue  # retried at the next tick, still before the TTL runs out
                logger.warning("conversation_lock_lost")
            lost.append(True)
            holder.cancel()
            return

    @asynccontextmanager
    async def hold(self, conversation_id: uuid.UUID) -> AsyncIterator[None]:
        key = f"rag:conv:{conversation_id}"
        token = secrets.token_hex(16)
        try:
            taken = await self._redis.set(key, token, nx=True, px=self._ttl_ms)
        except RedisError as error:
            logger.warning("conversation_lock_unavailable error=%s", type(error).__name__)
            raise ProblemError(503, "maintenance") from error
        if not taken:
            raise ConversationBusy()
        holder = asyncio.current_task()
        lost: list[bool] = []
        renewer = asyncio.create_task(self._renew(key, token, holder, lost))
        try:
            yield
        except asyncio.CancelledError:
            if not lost:  # an outside cancel goes on
                raise
        finally:
            renewer.cancel()
            # Shielded: a cancel landing here (the client left on `done`) still frees the
            # conversation instead of leaving it to the TTL.
            release = asyncio.ensure_future(self._redis.eval(_RELEASE, 1, key, token))
            try:
                await asyncio.shield(release)
            except RedisError as error:  # the TTL frees it
                logger.warning("conversation_unlock_failed error=%s", type(error).__name__)
            except asyncio.CancelledError:
                if not lost:
                    raise
            # A lost lock always ends in 503, wherever our cancel landed: in the body, in the
            # release, or swallowed by the body. Our one cancel request is withdrawn first.
            if lost:
                if holder.cancelling():
                    holder.uncancel()
                raise ProblemError(503, "maintenance")


# --- latency budget (Spec 03 section 14, RAG-130) -------------------------------------------------

STAGE_BUDGETS_MS: Mapping[str, int] = {
    "prepare": 15,
    "query_embedding": 250,
    "guard_embedding": 250,  # a follow-up's own words, judged before condensing
    "cache": 10,
    "search": 80,
    "rerank": 400,
    "prompt": 5,
    "first_sentence": 1100,
}


def over_budget(timings_ms: Mapping[str, int]) -> list[str]:
    """The stages past their p95 budget, each logged as a metric event (RAG-130)."""
    late = [stage for stage, budget in STAGE_BUDGETS_MS.items() if timings_ms.get(stage, 0) > budget]
    for stage in late:
        logger.info("metric stage_over_budget stage=%s ms=%d budget=%d", stage, timings_ms[stage], STAGE_BUDGETS_MS[stage])
    return late
