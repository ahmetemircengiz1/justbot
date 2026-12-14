"""Attack cooldown (SEC-012): an anonymous subject with 3 high guard signals within 10 minutes
only gets the polite refusal for 30 minutes.

State lives in Redis, keyed by a keyed HMAC of the subject within its scope (the bot): neither
the raw identifier nor an unkeyed hash an IP address could be brute-forced from is stored. The
key comes from the server secret (`derive_key(secret, GUARD_COOLDOWN_PURPOSE)`, app/security/keys.py). Times come from the caller's clock, so tests run on a fake one: the window is
a sorted set of signal times, the cooldown a stored end time. Redis down fails closed: the
question is refused (503 maintenance), never let through unjudged (SEC-065).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.errors import ProblemError

logger = logging.getLogger(__name__)

WINDOW_S = 600
THRESHOLD = 3
COOLDOWN_S = 1800

# KEYS: signals, cooldown. ARGV: now, member, window, threshold, cooldown. Returns 1 when the
# subject is cooling down after this signal.
_RECORD = """
local now = tonumber(ARGV[1])
redis.call('zremrangebyscore', KEYS[1], '-inf', now - tonumber(ARGV[3]))
redis.call('zadd', KEYS[1], now, ARGV[2])
redis.call('expire', KEYS[1], tonumber(ARGV[3]) + 60)
if redis.call('zcount', KEYS[1], now - tonumber(ARGV[3]), '+inf') >= tonumber(ARGV[4]) then
  local ends = now + tonumber(ARGV[5])
  local current = tonumber(redis.call('get', KEYS[2]) or '0')
  if ends > current then
    redis.call('set', KEYS[2], tostring(ends), 'EX', tonumber(ARGV[5]) + 60)
  end
  return 1
end
return 0
"""


class GuardCooldown:
    def __init__(
        self,
        redis: Redis,
        *,
        key: bytes,
        window_s: int = WINDOW_S,
        threshold: int = THRESHOLD,
        cooldown_s: int = COOLDOWN_S,
    ) -> None:
        if len(key) < 16:
            raise ValueError("cooldown key too short")
        self._redis = redis
        self._key = key
        self._window_s = window_s
        self._threshold = threshold
        self._cooldown_s = cooldown_s

    def _keys(self, scope: str, subject: str) -> tuple[str, str]:
        digest = hmac.new(self._key, f"{scope}\x00{subject}".encode(), hashlib.sha256).hexdigest()[:32]
        return f"guard:signals:{digest}", f"guard:cooldown:{digest}"

    async def cooling(self, scope: str, subject: str, *, now: float) -> bool:
        """True while the subject is in a cooldown."""
        _, cooldown = self._keys(scope, subject)
        try:
            until = await self._redis.get(cooldown)
        except RedisError as error:
            logger.warning("guard_cooldown_unavailable error=%s", type(error).__name__)
            raise ProblemError(503, "maintenance") from None
        return until is not None and float(until) > now

    async def record_high(self, scope: str, subject: str, *, now: float) -> bool:
        """Counts one high signal; True when the subject is cooling down from now on."""
        signals, cooldown = self._keys(scope, subject)
        member = f"{now:.6f}:{secrets.token_hex(4)}"
        try:
            started = await self._redis.eval(
                _RECORD, 2, signals, cooldown, now, member, self._window_s, self._threshold, self._cooldown_s
            )
        except RedisError as error:
            logger.warning("guard_cooldown_unavailable error=%s", type(error).__name__)
            raise ProblemError(503, "maintenance") from None
        if started:
            logger.warning("guard_cooldown_started scope=%s", scope)
        return bool(started)
