"""Escalating lockout after repeated failures (SEC-043).

Design: docs/kararlar/2026-12-07-giris-kilidi-redis.md. The subject is an
opaque key (the login flow passes an HMAC of the e-mail), so unknown and
known accounts lock identically. One hash per subject holds the failure
count, the lock level and the lock end; all decisions compare against the
app clock passed in, and the key TTL is cleanup only.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

from redis.asyncio import Redis

from app.clock import Clock
from app.services.limits.base import call_redis

KEY_PREFIX = "lock:"

_RECORD_FAILURE = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local threshold = tonumber(ARGV[2])
local fail_window = tonumber(ARGV[3])
local level_ttl = tonumber(ARGV[4])
local cleanup = tonumber(ARGV[5])
local schedule = {}
for i = 6, #ARGV do schedule[#schedule + 1] = tonumber(ARGV[i]) end

local d = redis.call('HMGET', key, 'fails', 'since', 'level', 'level_at', 'until')
local locked_until = tonumber(d[5]) or 0
if locked_until > now then
  return {1, locked_until - now}
end
local fails = tonumber(d[1]) or 0
local since = tonumber(d[2]) or now
if now - since >= fail_window then
  fails = 0
  since = now
end
local level = tonumber(d[3]) or 0
local level_at = tonumber(d[4]) or 0
if level > 0 and now - level_at >= level_ttl then
  level = 0
end
fails = fails + 1
if fails >= threshold then
  level = math.min(level + 1, #schedule)
  local duration = schedule[level]
  redis.call('HSET', key, 'fails', 0, 'since', now, 'level', level, 'level_at', now, 'until', now + duration)
  redis.call('PEXPIRE', key, cleanup)
  return {1, duration}
end
redis.call('HSET', key, 'fails', fails, 'since', since, 'level', level, 'level_at', level_at, 'until', 0)
redis.call('PEXPIRE', key, cleanup)
return {0, 0}
"""


def _ms(delta: timedelta) -> int:
    return int(delta.total_seconds() * 1000)


class AccountLockout:
    def __init__(
        self,
        redis: Redis,
        clock: Clock,
        *,
        threshold: int,
        schedule: Sequence[timedelta],
        failure_window: timedelta,
        level_ttl: timedelta,
    ) -> None:
        if threshold < 1 or not schedule:
            raise ValueError("threshold and schedule are required")
        self._redis = redis
        self._clock = clock
        self._threshold = threshold
        self._schedule = [_ms(d) for d in schedule]
        self._failure_window = _ms(failure_window)
        self._level_ttl = _ms(level_ttl)
        # Keep state at least as long as any decision can still depend on it.
        self._cleanup = max(self._failure_window, self._level_ttl) + max(self._schedule)
        self._record = redis.register_script(_RECORD_FAILURE)

    def _now_ms(self) -> int:
        return int(self._clock().timestamp() * 1000)

    async def locked_for_ms(self, subject: str) -> int:
        """Milliseconds until the subject's lock ends; 0 when it is not locked."""
        raw = await call_redis("lockout_check", self._redis.hget(KEY_PREFIX + subject, "until"))
        until = int(raw) if raw else 0
        return max(0, until - self._now_ms())

    async def record_failure(self, subject: str) -> int:
        """Count one failure; returns the lock length in ms when this failure locks (or is locked), else 0."""
        args = [self._now_ms(), self._threshold, self._failure_window, self._level_ttl, self._cleanup, *self._schedule]
        locked, remaining = await call_redis("lockout_record", self._record(keys=[KEY_PREFIX + subject], args=args))
        return int(remaining) if locked else 0

    async def clear(self, subject: str) -> None:
        await call_redis("lockout_clear", self._redis.delete(KEY_PREFIX + subject))
