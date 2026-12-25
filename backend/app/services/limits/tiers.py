"""Tiered rate limits and the end-user question allowance (SEC-060, SEC-061, SEC-062, SEC-065).

`TieredLimiter.hit` checks every tier of one request in a single Lua script: each tier's
sliding-window log is trimmed and counted, in order; the first full tier refuses the request
and nothing is recorded anywhere, otherwise the hit is recorded in every tier at once. So a
request refused by its bot's tier never spends its IP's or its session's budget, and concurrent
callers can never pass a full tier. Time comes from the app clock (argument), so tests can
freeze it.

The question allowance is two tiers on top of the rate limits: the anonymous subject (the HMAC
of the widget's random id, never the raw id) and, against an id cleared to start over, the IP
at 20 times the subject's allowance (a campus NAT puts many students behind one address).

Every Redis failure fails closed: `LimiterUnavailable` (503), never an unlimited pass.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from redis.asyncio import Redis

from app.clock import Clock
from app.errors import ProblemError
from app.services.limits.base import LimitDecision, call_redis, seconds_ceil

logger = logging.getLogger(__name__)
KEY_PREFIX = "rl:t:"
CLEANUP_SLACK_MS = 60_000
IP_ALLOWANCE_FACTOR = 20  # SEC-061; the default of `Settings.question_ip_factor`
MAX_TIERS = 10

TierName = Literal["global", "institution", "bot", "widget", "api_key", "session", "ip", "subject", "subject_ip"]

# KEYS: one per tier, in order. ARGV: now, member, slack, then (window_ms, limit) per tier.
_HIT = """
local now = tonumber(ARGV[1])
local member = ARGV[2]
local slack = tonumber(ARGV[3])
local counts = {}
-- When the entry at `index` (0 = oldest) leaves the window. A limit lowered below the count
-- frees a slot only once count - limit + 1 entries have left: index count - limit.
local function reset_of(key, window, index)
  local entry = redis.call('ZRANGE', key, index, index, 'WITHSCORES')
  if entry[2] then
    return tonumber(entry[2]) + window - now
  end
  return window
end
-- Every tier is checked: a refusal names the widest full tier and waits for the latest of
-- the full tiers to free a slot, so a client that waits as told is not refused again.
local refused, wait = nil, 0
for i = 1, #KEYS do
  local window = tonumber(ARGV[2 + 2 * i])
  local limit = tonumber(ARGV[3 + 2 * i])
  redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now - window)
  local count = redis.call('ZCARD', KEYS[i])
  if count >= limit then
    refused = refused or i
    wait = math.max(wait, reset_of(KEYS[i], window, count - limit))
  end
  counts[i] = count
end
if refused then
  return {0, refused, 0, wait}
end
local tightest, least, reset = 1, nil, 0
for i = 1, #KEYS do
  local window = tonumber(ARGV[2 + 2 * i])
  local limit = tonumber(ARGV[3 + 2 * i])
  redis.call('ZADD', KEYS[i], now, member)
  redis.call('PEXPIRE', KEYS[i], window + slack)
  local left = limit - counts[i] - 1
  if least == nil or left < least then
    tightest, least, reset = i, left, reset_of(KEYS[i], window, 0)
  end
end
return {1, tightest, least, reset}
"""


# The same counting without recording: KEYS and ARGV as in _HIT (the member is unused). The
# reset is when the next slot frees, as _HIT computes it (a limit lowered below the count waits
# for count - limit + 1 entries to leave), and -1 when nothing is counted.
_PEEK = """
local now = tonumber(ARGV[1])
local tightest, least, reset = 1, nil, 0
for i = 1, #KEYS do
  local window = tonumber(ARGV[2 + 2 * i])
  local limit = tonumber(ARGV[3 + 2 * i])
  local count = redis.call('ZCOUNT', KEYS[i], now - window + 1, '+inf')
  local left = limit - count
  if least == nil or left < least then
    local reset_at = -1
    if count > 0 then
      local index = 0
      if count >= limit then
        index = count - limit
      end
      local entry = redis.call('ZRANGEBYSCORE', KEYS[i], now - window + 1, '+inf', 'WITHSCORES', 'LIMIT', index, 1)
      reset_at = tonumber(entry[2]) + window - now
    end
    tightest, least, reset = i, left, reset_at
  end
end
return {1, tightest, least, reset}
"""


_FORGET = """
for i = 1, #KEYS do
  redis.call('ZREM', KEYS[i], ARGV[1])
end
return 1
"""


@dataclass(frozen=True)
class Tier:
    name: TierName
    key: str  # the tier's subject; hashed before it names a Redis key
    limit: int
    window: timedelta


@dataclass(frozen=True)
class TierDecision:
    """The request's verdict: on refusal the tier that refused; on a pass the tightest tier
    (fewest hits left), whose numbers the RateLimit headers carry."""

    allowed: bool
    tier: TierName
    limit: int
    remaining: int
    reset_ms: int

    def headers(self) -> dict[str, str]:
        return LimitDecision(self.allowed, self.limit, self.remaining, self.reset_ms).headers()


class TieredLimiter:
    def __init__(self, redis: Redis, clock: Clock) -> None:
        self._clock = clock
        self._redis = redis
        self._script = redis.register_script(_HIT)
        self._peek = redis.register_script(_PEEK)

    async def hit(self, tiers: Sequence[Tier], *, member: str | None = None) -> TierDecision:
        """Record one request in every tier if none is full; else record nothing and name the
        first full tier. A caller that may take the request back names it (`member`)."""
        return await self._run(self._script, "tiered_limit_hit", tiers, member)

    async def forget(self, tiers: Sequence[Tier], member: str) -> None:
        """Take back one request recorded by `hit` under `member` (work it paid for never
        happened)."""
        keys = self._keys(tiers)
        await call_redis("tiered_limit_forget", self._redis.eval(_FORGET, len(keys), *keys, member))

    async def peek(self, tiers: Sequence[Tier]) -> TierDecision:
        """What `hit` would leave, without recording anything: the tightest tier's remaining
        count and when its next slot frees (`allowed` is always true). `reset_ms` is -1 when
        that tier has counted nothing."""
        return await self._run(self._peek, "tiered_limit_peek", tiers)

    @staticmethod
    def _keys(tiers: Sequence[Tier]) -> list[str]:
        # Ids are hashed: a session token or an address never stands in a Redis key name.
        return [f"{KEY_PREFIX}{t.name}:{hashlib.sha256(t.key.encode()).hexdigest()[:32]}" for t in tiers]

    async def _run(self, script: Any, event: str, tiers: Sequence[Tier], member: str | None = None) -> TierDecision:
        if not 1 <= len(tiers) <= MAX_TIERS:
            raise ValueError("between 1 and 10 tiers")
        if len({t.name for t in tiers}) != len(tiers):
            raise ValueError("a tier may appear once")
        args: list[int | str] = []
        for tier in tiers:
            window_ms = int(tier.window.total_seconds() * 1000)
            if tier.limit < 1 or window_ms < 1:
                raise ValueError("a tier needs a positive limit and window")
            args += [window_ms, tier.limit]
        now_ms = int(self._clock().timestamp() * 1000)
        member = member or f"{now_ms}-{secrets.token_hex(8)}"
        keys = self._keys(tiers)
        allowed, index, remaining, reset_ms = await call_redis(
            event, script(keys=keys, args=[now_ms, member, CLEANUP_SLACK_MS, *args])
        )
        tier = tiers[int(index) - 1]
        reset = int(reset_ms)  # -1 (peek only): nothing counted
        reset = reset if reset == -1 else max(0, reset)
        return TierDecision(bool(allowed), tier.name, tier.limit, max(0, int(remaining)), reset)


# --- request tiers (SEC-062) ----------------------------------------------------------------------


@dataclass(frozen=True)
class RateSettings:
    """Requests per minute per tier. Values come from configuration (`Settings`)."""

    global_per_minute: int
    institution_per_minute: int
    bot_per_minute: int
    widget_per_minute: int
    api_key_per_minute: int
    session_per_minute: int
    ip_per_minute: int

    @classmethod
    def from_settings(cls, settings: Any) -> RateSettings:
        return cls(
            global_per_minute=settings.rate_global_per_minute,
            institution_per_minute=settings.rate_institution_per_minute,
            bot_per_minute=settings.rate_bot_per_minute,
            widget_per_minute=settings.rate_widget_per_minute,
            api_key_per_minute=settings.rate_api_key_per_minute,
            session_per_minute=settings.rate_session_per_minute,
            ip_per_minute=settings.rate_ip_per_minute,
        )


@dataclass(frozen=True)
class RequestScope:
    """Who a request comes from and what it reaches; a tier is checked only when its id is set.
    The IP is the client address the trusted proxy reports."""

    ip: str
    institution_id: str | None = None
    bot_id: str | None = None
    widget_id: str | None = None
    api_key_id: str | None = None
    session_id: str | None = None
    ip_bucket: str = ""  # a family of calls counted apart from the others by the same address


_MINUTE = timedelta(minutes=1)


_BRACKETED_RE = re.compile(r"\[([0-9A-Fa-f:.]+)\](?::\d{1,5})?")
_IPV4_PORT_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3}):\d{1,5}")


def _parse_address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An address as a proxy may forward it: bare, IPv4 with a port, or bracketed IPv6 with or
    without a port."""
    for pattern in (_BRACKETED_RE, _IPV4_PORT_RE):
        match = pattern.fullmatch(text)
        if match:
            text = match.group(1)
            break
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def address_key(ip: str) -> str:
    """The IP as a tier counts it: an IPv4 address in canonical form; an IPv6 address by its
    /64 prefix, which one subscriber holds whole (changing the interface id is no new client);
    an IPv4-mapped IPv6 address as its IPv4. Anything unparsable, or no address, shares one
    bucket ("unknown"): never none."""
    address = _parse_address((ip or "").strip())
    if address is None:
        if ip:
            logger.warning("address_unknown")
        return "unknown"
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, 64), strict=False))
    return str(address)


def request_tiers(scope: RequestScope, rates: RateSettings) -> list[Tier]:
    """The tiers of one request, widest first: global, institution, bot, widget, API key,
    session, IP. A refusal names the widest full tier."""
    candidates: list[tuple[TierName, str | None, int]] = [
        ("global", "all", rates.global_per_minute),
        ("institution", scope.institution_id, rates.institution_per_minute),
        ("bot", scope.bot_id, rates.bot_per_minute),
        ("widget", scope.widget_id, rates.widget_per_minute),
        ("api_key", scope.api_key_id, rates.api_key_per_minute),
        ("session", scope.session_id, rates.session_per_minute),
        # No address (a misconfigured proxy): every such request shares one bucket, never none.
        ("ip", scope.ip_bucket + address_key(scope.ip), rates.ip_per_minute),
    ]
    return [Tier(name, key, limit, _MINUTE) for name, key, limit in candidates if key]


async def check_rate(limiter: TieredLimiter, scope: RequestScope, rates: RateSettings) -> TierDecision:
    """Raise 429 `rate_limited` with Retry-After and RateLimit headers when a tier is full."""
    decision = await limiter.hit(request_tiers(scope, rates))
    if not decision.allowed:
        raise ProblemError(429, "rate_limited", decision.headers())
    return decision


# --- question allowance (SEC-060, SEC-061) ---------------------------------------------------------


@dataclass(frozen=True)
class AllowanceSettings:
    """N questions per W hours for one anonymous subject. `questions` and `window` are the
    platform defaults; a bot may set its own, never above the platform caps."""

    questions: int
    window: timedelta
    max_questions: int
    max_window: timedelta
    ip_factor: int = IP_ALLOWANCE_FACTOR

    @classmethod
    def from_settings(cls, settings: Any) -> AllowanceSettings:
        return cls(
            questions=settings.question_allowance,
            window=timedelta(hours=settings.question_window_hours),
            max_questions=settings.question_allowance_max,
            max_window=timedelta(hours=settings.question_window_hours_max),
            ip_factor=settings.question_ip_factor,
        )

    def for_bot(self, bot_settings: Mapping[str, Any]) -> tuple[int, timedelta]:
        """The bot's allowance: its own numbers when set and valid, clamped to the caps."""
        questions = _positive_int(bot_settings.get("question_allowance")) or self.questions
        hours = _positive_int(bot_settings.get("question_window_hours"))
        max_hours = self.max_window // timedelta(hours=1)
        window = timedelta(hours=min(hours, max_hours)) if hours else self.window
        return min(questions, self.max_questions), min(window, self.max_window)


def _positive_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _zone(name: str) -> ZoneInfo:
    """The institution's zone; UTC when the name is unknown, so a bad row never turns the 429
    into a 500."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):  # OSError: an over-long or odd name
        logger.warning("allowance_zone_unknown")
        return ZoneInfo("UTC")


def subject_key(secret: bytes, widget_id: str, raw_id: str) -> str:
    """The anonymous subject as stored: an HMAC of the widget's random id, scoped to the widget.
    The raw id never reaches Redis or a log."""
    message = f"justbot-subject-v1|{widget_id}|{raw_id}".encode()
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Allowance:
    remaining: int  # returned with the answer's `done` event (SEC-060)
    # When the next question frees up; None when nothing is counted (only from `allowance_left`).
    resets_at: datetime | None


class AllowanceExhausted(ProblemError):
    """429 `usage_limit_reached`: the subject (or its IP) has no question left. The problem body
    says when it renews, as a wall-clock time in the institution's zone."""

    def __init__(self, resets_at: datetime, zone: str, retry_ms: int, now: datetime) -> None:
        self.resets_at = resets_at
        tz = _zone(zone)
        local = resets_at.astimezone(tz)
        # The time alone today; with the date on another day (a window may span days).
        same_day = local.date() == now.astimezone(tz).date()
        shown = local.strftime("%H:%M" if same_day else "%d.%m.%Y %H:%M")
        super().__init__(
            429,
            "usage_limit_reached",
            {"Retry-After": str(seconds_ceil(retry_ms))},
            extensions={"resets_at": resets_at.isoformat(), "resets_local": shown},
        )
        self.resets_at = resets_at


def _allowance_tiers(
    subject: str, ip: str | None, widget_id: str, bot_id: str, allowance: tuple[int, timedelta], ip_factor: int
) -> list[Tier]:
    questions, window = allowance
    own = Tier("subject", f"{widget_id}:{subject}", questions, window)
    if ip is None:  # asked through an institution's server: its address says nothing of the asker
        return [own]
    return [
        own,
        # Per bot, across its widgets: an id cleared to start over meets one ceiling (SEC-061).
        Tier("subject_ip", f"{bot_id}:{address_key(ip)}", questions * ip_factor, window),
    ]


async def allowance_left(
    limiter: TieredLimiter, clock: Clock, *, subject: str, widget_id: str, allowance: tuple[int, timedelta]
) -> Allowance:
    """The questions the subject has left on the widget, counting nothing (the session answer).
    Only the subject's own tier: the address ceiling is per bot and no bot is chosen yet."""
    questions, window = allowance
    decision = await limiter.peek([Tier("subject", f"{widget_id}:{subject}", questions, window)])
    if decision.reset_ms < 0:
        return Allowance(decision.remaining, None)
    return Allowance(decision.remaining, clock() + timedelta(milliseconds=decision.reset_ms))


async def require_question(
    limiter: TieredLimiter,
    clock: Clock,
    *,
    subject: str,
    ip: str | None,
    widget_id: str,
    bot_id: str,
    allowance: tuple[int, timedelta],
    zone: str,
    ip_factor: int = IP_ALLOWANCE_FACTOR,
) -> None:
    """What `spend_question` would refuse, counting nothing: raise `AllowanceExhausted` when the
    subject or its IP has no question left. The chat path checks before its stream starts (an
    ordinary 429 with Retry-After) and spends once the conversation is its own."""
    decision = await limiter.peek(_allowance_tiers(subject, ip, widget_id, bot_id, allowance, ip_factor))
    if decision.remaining <= 0:
        reset_ms = max(0, decision.reset_ms)
        raise AllowanceExhausted(clock() + timedelta(milliseconds=reset_ms), zone, reset_ms, clock())


async def refund_question(
    limiter: TieredLimiter,
    *,
    subject: str,
    ip: str | None,
    widget_id: str,
    bot_id: str,
    allowance: tuple[int, timedelta],
    member: str,
    ip_factor: int = IP_ALLOWANCE_FACTOR,
) -> None:
    """Give back a question `spend_question` counted under `member`."""
    await limiter.forget(_allowance_tiers(subject, ip, widget_id, bot_id, allowance, ip_factor), member)


async def spend_question(
    limiter: TieredLimiter,
    clock: Clock,
    *,
    subject: str,
    ip: str | None,
    widget_id: str,
    bot_id: str,
    allowance: tuple[int, timedelta],
    zone: str,
    ip_factor: int = IP_ALLOWANCE_FACTOR,
    member: str | None = None,
) -> Allowance:
    """Count one question against the subject and its IP; raise `AllowanceExhausted` when
    either has none left (nothing is counted then). `member` lets `refund_question` take it
    back."""
    decision = await limiter.hit(_allowance_tiers(subject, ip, widget_id, bot_id, allowance, ip_factor), member=member)
    resets_at = clock() + timedelta(milliseconds=decision.reset_ms)
    if not decision.allowed:
        raise AllowanceExhausted(resets_at, zone, decision.reset_ms, clock())
    return Allowance(decision.remaining, resets_at)


__all__ = [
    "Allowance",
    "AllowanceExhausted",
    "allowance_left",
    "AllowanceSettings",
    "IP_ALLOWANCE_FACTOR",
    "refund_question",
    "require_question",
    "RateSettings",
    "RequestScope",
    "Tier",
    "TierDecision",
    "TieredLimiter",
    "check_rate",
    "request_tiers",
    "spend_question",
    "subject_key",
]
