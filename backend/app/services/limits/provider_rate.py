"""The LLM provider's rate limits, shared by every process (OPS-042).

The provider counts requests and tokens per minute for the whole account, so a per-process
bucket would let N processes send N times the limit. One Lua script books a call on the current
minute's two counters (requests and estimated tokens) only when both have room, so concurrent
callers on any host never pass either limit. The estimate is the ledger's (`estimate_llm`: input
by length, output at its ceiling), never corrected down: a minute is over before most answers
are, and erring high keeps the provider's 429s away.

A call without room is refused before anything goes out with `ProviderRateLimited` (a QUOTA
kind, like the token ledger): the chat answers in search-only mode at once instead of queueing
questions behind the limit; the publish gate retries later. Redis unavailable refuses too (fail
closed, SEC-065). Design: docs/kararlar/2026-12-24-llm-hiz-siniri.md.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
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

# KEYS: requests counter, tokens counter. ARGV: request limit, token limit, tokens, ttl.
# Returns {1} when booked, {0, 1} when the requests are full, {0, 2} when the tokens are.
_BOOK = """
local requests = tonumber(redis.call('GET', KEYS[1]) or '0')
local tokens = tonumber(redis.call('GET', KEYS[2]) or '0')
if requests + 1 > tonumber(ARGV[1]) then
  return {0, 1}
end
if tokens + tonumber(ARGV[3]) > tonumber(ARGV[2]) then
  return {0, 2}
end
redis.call('INCRBY', KEYS[1], 1)
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[4]))
redis.call('INCRBY', KEYS[2], tonumber(ARGV[3]))
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[4]))
return {1}
"""


class ProviderRateLimited(ProviderError):
    """The provider's per-minute limit has no room for this call; nothing went out."""

    def __init__(self, provider: str, limit: str) -> None:
        super().__init__(ProviderErrorKind.QUOTA, provider, f"provider rate limit: {limit}")
        self.limit = limit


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
        self._clock = clock or (lambda: datetime.now(UTC))

    async def acquire(self, provider: str, tokens: int) -> None:
        """Book one call of `tokens` on this minute, or raise `ProviderRateLimited`. A call larger
        than the whole token limit can never pass: it is refused like a full minute."""
        if tokens < 1:
            raise ValueError("a call books at least one token")
        minute = self._clock().astimezone(UTC).strftime("%Y%m%d%H%M")
        keys = [f"{KEY_PREFIX}{provider}:requests:{minute}", f"{KEY_PREFIX}{provider}:tokens:{minute}"]
        args = [self._limits.requests_per_minute, self._limits.tokens_per_minute, tokens, KEY_TTL_SECONDS]
        try:
            reply = await call_redis("provider_rate_book", self._book(keys=keys, args=args))
        except LimiterUnavailable:
            raise ProviderRateLimited(provider, "unavailable") from None
        if int(reply[0]) != 1:
            limit = "requests" if int(reply[1]) == 1 else "tokens"
            logger.warning("provider_rate_limited provider=%s limit=%s", provider, limit)
            raise ProviderRateLimited(provider, limit)


class RateLimitedLLM(LLMProvider):
    """An LLM whose every call first books its place under the provider's shared limits. Placed
    outside the ledger's `MeteredLLM`, so a refused call reserves no budget."""

    def __init__(self, inner: LLMProvider, limiter: ProviderRateLimiter) -> None:
        self._inner = inner
        self._limiter = limiter
        self.name = inner.name
        self.model_id = inner.model_id

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:  # type: ignore[override]
        await self._limiter.acquire(self.name, estimate_llm(request))
        async for event in self._inner.stream(request):
            yield event
