"""The LLM provider's rate limits, shared by every process (OPS-042).

The provider counts requests and tokens per minute for the whole account, so a per-process
bucket would let N processes send N times the limit. One Lua script books a call on the current
minute's two counters (requests and estimated tokens) only when both have room, so concurrent
callers on any host never pass either limit. The estimate is the ledger's (`estimate_llm`: input
by length, output at its ceiling), never corrected down: a minute is over before most answers
are, and erring high keeps the provider's 429s away.

The minute is Redis's own (TIME inside the script), so hosts whose clocks differ a little still
share one minute. Keys are built in the script: a single Redis, not a cluster (as every limiter).

A call without room is refused before anything goes out with `ProviderRateLimited` (a QUOTA
kind, like the token ledger): the chat answers in search-only mode at once instead of queueing
questions behind the limit; a background job (the publish gate) waits for the next minute a few
times first. Redis unavailable refuses (fail closed, SEC-065). The limiter sits inside the
ledger's `MeteredLLM`: a call the bot's budget refuses never takes a place in the shared minute,
and a refused call settles its reservation at zero. Design: docs/kararlar/2026-12-24-llm-hiz-siniri.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.llm import LLMEvent, LLMProvider, LLMRequest
from app.services.limits.base import LimiterUnavailable, call_redis
from app.services.limits.quota import estimate_llm

logger = logging.getLogger(__name__)

KEY_PREFIX = "provider_rate:"
KEY_TTL_SECONDS = 120  # a minute's counters outlive it by a minute, for clocks a little apart

# ARGV: key prefix, request limit, token limit, tokens, ttl, minute ('' = Redis's own clock).
# Returns {1} when booked, {0, 1, ms} when the requests are full, {0, 2, ms} when the tokens are;
# ms: until the next minute.
_BOOK = """
local now = redis.call('TIME')
local seconds = tonumber(now[1])
local minute = ARGV[6]
if minute == '' then
  minute = tostring(math.floor(seconds / 60))
end
local wait = (60 - (seconds % 60)) * 1000 - math.floor(tonumber(now[2]) / 1000)
local rkey = ARGV[1] .. ':requests:' .. minute
local tkey = ARGV[1] .. ':tokens:' .. minute
local requests = tonumber(redis.call('GET', rkey) or '0')
local tokens = tonumber(redis.call('GET', tkey) or '0')
if requests + 1 > tonumber(ARGV[2]) then
  return {0, 1, wait}
end
if tokens + tonumber(ARGV[4]) > tonumber(ARGV[3]) then
  return {0, 2, wait}
end
redis.call('INCRBY', rkey, 1)
redis.call('EXPIRE', rkey, tonumber(ARGV[5]))
redis.call('INCRBY', tkey, tonumber(ARGV[4]))
redis.call('EXPIRE', tkey, tonumber(ARGV[5]))
return {1}
"""


class ProviderRateLimited(ProviderError):
    """The provider's per-minute limit has no room for this call; nothing went out."""

    def __init__(self, provider: str, limit: str, retry_after_ms: int = 0) -> None:
        super().__init__(ProviderErrorKind.QUOTA, provider, f"provider rate limit: {limit}")
        self.limit = limit
        self.retry_after_ms = retry_after_ms  # until the next minute; 0 when unknown


@dataclass(frozen=True)
class ProviderLimits:
    requests_per_minute: int
    tokens_per_minute: int

    def __post_init__(self) -> None:
        if self.requests_per_minute < 1 or self.tokens_per_minute < 1:
            raise ValueError("provider limits must be positive")

    @classmethod
    def llm(cls, settings: object) -> ProviderLimits:
        return cls(
            requests_per_minute=settings.llm_requests_per_minute,  # type: ignore[attr-defined]
            tokens_per_minute=settings.llm_tokens_per_minute,  # type: ignore[attr-defined]
        )


class ProviderRateLimiter:
    def __init__(self, redis: Redis, limits: ProviderLimits, *, clock: Callable[[], datetime] | None = None) -> None:
        self._book = redis.register_script(_BOOK)
        self._limits = limits
        self._clock = clock  # tests only: production reads Redis's clock

    async def acquire(self, provider: str, tokens: int) -> None:
        """Book one call of `tokens` on this minute, or raise `ProviderRateLimited`. A call larger
        than the whole token limit can never pass: it is refused like a full minute."""
        if tokens < 1:
            raise ValueError("a call books at least one token")
        minute = "" if self._clock is None else self._clock().astimezone(UTC).strftime("t%Y%m%d%H%M")
        args = [
            f"{KEY_PREFIX}{provider}",
            self._limits.requests_per_minute,
            self._limits.tokens_per_minute,
            tokens,
            KEY_TTL_SECONDS,
            minute,
        ]
        try:
            reply = await call_redis("provider_rate_book", self._book(keys=[], args=args))
        except LimiterUnavailable:
            raise ProviderRateLimited(provider, "unavailable") from None
        if int(reply[0]) != 1:
            limit = "requests" if int(reply[1]) == 1 else "tokens"
            logger.warning("provider_rate_limited provider=%s limit=%s", provider, limit)
            raise ProviderRateLimited(provider, limit, max(0, int(reply[2])))


class RateLimitedLLM(LLMProvider):
    """An LLM whose every call first books its place under the provider's shared limits. Wrapped
    by the ledger's `MeteredLLM` (budget first, then the shared minute).

    `waits`: how many times a full minute is waited out before the refusal is raised. The chat
    never waits (0: search-only at once); a background job may (the publish gate)."""

    def __init__(
        self,
        inner: LLMProvider,
        limiter: ProviderRateLimiter,
        *,
        waits: int = 0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._inner = inner
        self._limiter = limiter
        self._waits = waits
        self._sleep = sleep
        self.name = inner.name
        self.model_id = inner.model_id

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:  # type: ignore[override]
        tokens = estimate_llm(request)
        for attempt in range(self._waits + 1):
            try:
                await self._limiter.acquire(self.name, tokens)
                break
            except ProviderRateLimited as refused:
                if attempt == self._waits or refused.limit == "unavailable" or refused.retry_after_ms <= 0:
                    raise
                await self._sleep(refused.retry_after_ms / 1000 + 0.05)
        async for event in self._inner.stream(request):
            yield event
