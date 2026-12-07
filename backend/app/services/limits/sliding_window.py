"""Sliding-window log limiter (SEC-062).

Each allowed hit is a member of a sorted set scored by its time in
milliseconds. One Lua script drops members older than the window, counts the
rest and adds the new hit only if the count is below the limit, so concurrent
callers can never exceed the limit. Time comes from the app clock (argument),
so tests can freeze it. The key TTL is cleanup only and carries slack, so a
key never vanishes while a decision (on any instance's clock) still needs it.
"""

from __future__ import annotations

import secrets
from datetime import timedelta

from redis.asyncio import Redis

from app.clock import Clock
from app.services.limits.base import LimitDecision, call_redis

KEY_PREFIX = "rl:"
CLEANUP_SLACK_MS = 60_000

_HIT = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
local allowed = 0
if count < limit then
  redis.call('ZADD', key, now, ARGV[4])
  count = count + 1
  allowed = 1
end
redis.call('PEXPIRE', key, window + tonumber(ARGV[5]))
local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local reset = window
if oldest[2] then
  reset = tonumber(oldest[2]) + window - now
end
return {allowed, limit - count, reset}
"""


class SlidingWindowLimiter:
    def __init__(self, redis: Redis, clock: Clock) -> None:
        self._clock = clock
        self._script = redis.register_script(_HIT)

    async def hit(self, key: str, *, limit: int, window: timedelta) -> LimitDecision:
        """Record one attempt under `key` if the window has room; report the decision."""
        if limit < 1:
            raise ValueError("limit must be at least 1")
        window_ms = int(window.total_seconds() * 1000)
        if window_ms < 1:
            raise ValueError("window must be positive")
        now_ms = int(self._clock().timestamp() * 1000)
        member = f"{now_ms}-{secrets.token_hex(8)}"
        allowed, remaining, reset_ms = await call_redis(
            "sliding_window_hit",
            self._script(keys=[KEY_PREFIX + key], args=[now_ms, window_ms, limit, member, CLEANUP_SLACK_MS]),
        )
        return LimitDecision(bool(allowed), limit, max(0, int(remaining)), max(0, int(reset_ms)))
