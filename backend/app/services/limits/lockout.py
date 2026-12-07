"""Escalating lockout after repeated attempts (SEC-043).

Design: docs/kararlar/2026-12-07-giris-kilidi-redis.md. The subject is an
opaque key (the login flow passes an HMAC of the e-mail), so unknown and
known accounts lock identically.

Attempts are *reserved* before the expensive check, in one atomic step that
also checks the lock: the threshold-th reservation sets the lock at once. So
parallel requests cannot all slip past a lock that is about to be set; at
most `threshold` checks run per lock period, however many arrive together.
A successful check clears the subject. Requests refused by a lock never
reach the check, so there is nothing of theirs to count.

All decisions compare against the app clock passed in; the key TTL is
cleanup only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from redis.asyncio import Redis

from app.clock import Clock
from app.services.limits.base import call_redis

_RESERVE = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local threshold = tonumber(ARGV[2])
local attempt_window = tonumber(ARGV[3])
local level_ttl = tonumber(ARGV[4])
local cleanup = tonumber(ARGV[5])
local schedule = {}
for i = 6, #ARGV do schedule[#schedule + 1] = tonumber(ARGV[i]) end

local d = redis.call('HMGET', key, 'attempts', 'since', 'level', 'level_at', 'until')
local locked_until = tonumber(d[5]) or 0
if locked_until > now then
  return {0, locked_until - now}
end
local attempts = tonumber(d[1]) or 0
local since = tonumber(d[2]) or now
if now - since >= attempt_window then
  attempts = 0
  since = now
end
local level = tonumber(d[3]) or 0
local level_at = tonumber(d[4]) or 0
if level > 0 and now - level_at >= level_ttl then
  level = 0
end
attempts = attempts + 1
local until_ = 0
if attempts >= threshold then
  level = math.min(level + 1, #schedule)
  level_at = now
  until_ = now + schedule[level]
  attempts = 0
  since = now
end
redis.call('HSET', key, 'attempts', attempts, 'since', since, 'level', level, 'level_at', level_at, 'until', until_)
redis.call('PEXPIRE', key, cleanup)
return {1, 0}
"""


# Forget attempts and the lock but keep the level; never creates a key (so never one without TTL).
_CLEAR_KEEP_LEVEL = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  redis.call('HSET', KEYS[1], 'attempts', 0, 'until', 0)
end
return 1
"""


@dataclass(frozen=True)
class Reservation:
    allowed: bool
    locked_ms: int  # when refused: milliseconds until the lock ends


def _ms(delta: timedelta) -> int:
    return int(delta.total_seconds() * 1000)


class AccountLockout:
    def __init__(
        self,
        redis: Redis,
        clock: Clock,
        *,
        key_prefix: str,
        threshold: int,
        schedule: Sequence[timedelta],
        attempt_window: timedelta,
        level_ttl: timedelta,
    ) -> None:
        if threshold < 1 or not schedule or not key_prefix:
            raise ValueError("key_prefix, threshold and schedule are required")
        self._redis = redis
        self._clock = clock
        self._prefix = key_prefix
        self._threshold = threshold
        self._schedule = [_ms(d) for d in schedule]
        self._attempt_window = _ms(attempt_window)
        self._level_ttl = _ms(level_ttl)
        # Keep state at least as long as any decision can still depend on it.
        self._cleanup = max(self._attempt_window, self._level_ttl) + max(self._schedule)
        self._reserve = redis.register_script(_RESERVE)
        self._clear_keep_level = redis.register_script(_CLEAR_KEEP_LEVEL)

    def _now_ms(self) -> int:
        return int(self._clock().timestamp() * 1000)

    async def reserve(self, subject: str) -> Reservation:
        """Count one attempt unless the subject is locked; the threshold-th attempt sets the lock."""
        args = [self._now_ms(), self._threshold, self._attempt_window, self._level_ttl, self._cleanup, *self._schedule]
        allowed, locked_ms = await call_redis("lockout_reserve", self._reserve(keys=[self._prefix + subject], args=args))
        return Reservation(bool(allowed), int(locked_ms))

    async def locked_for_ms(self, subject: str) -> int:
        """Milliseconds until the subject's lock ends; 0 when it is not locked."""
        raw = await call_redis("lockout_check", self._redis.hget(self._prefix + subject, "until"))
        until = int(raw) if raw else 0
        return max(0, until - self._now_ms())

    async def clear(self, subject: str, *, keep_level: bool = False) -> None:
        """After a successful check: attempts and any lock are forgotten; the escalation
        level too unless `keep_level` (it then decays on its own after `level_ttl`)."""
        key = self._prefix + subject
        if keep_level:
            await call_redis("lockout_clear", self._clear_keep_level(keys=[key]))
        else:
            await call_redis("lockout_clear", self._redis.delete(key))
