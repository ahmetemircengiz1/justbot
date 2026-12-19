"""Token quota ledger (SEC-063, RAG §13 budget mode).

Every paid call (LLM, embedding) reserves its estimated tokens before it goes out, on three
budgets at once: the bot's day, the institution's month and the platform's day. One Lua
script checks and books all of them, so concurrent reservations never pass a ceiling. After
the call the reservation is corrected to what was billed; a call whose usage is unknown keeps
its estimate (never zero). When a reservation cannot be made, the call is not made: the
caller sees a `ProviderError(QUOTA)` and degrades (cache hits and search-only answers keep
working). The first time a budget passes its warning share in a period, the ledger reports it
once, and the notifier tells the owners.

Design: docs/kararlar/2026-12-14-kota-defteri.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import math
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from redis.asyncio import Redis

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EmbeddingProvider, EmbeddingTask, Vector
from app.providers.llm import Finished, LLMEvent, LLMProvider, LLMRequest, TokenUsage
from app.services.limits.base import LimiterUnavailable, call_redis

logger = logging.getLogger(__name__)

KEY_PREFIX = "quota:"
CHARS_PER_TOKEN = 3  # a cautious estimate for Turkish and English text: more tokens, never fewer
# A booked period is kept a day past its end, so a late correction still lands on it.
_GRACE = timedelta(days=1)

BudgetName = Literal["platform", "institution", "bot"]

# KEYS: n booked counters, n warning flags, n billed counters. ARGV: amount, billed, n, check
# ('1' or '0'), then per budget i: limit, expire_at (unix seconds), warn_at (tokens), at 3i+2,
# 3i+3, 3i+4.
# - The booked counter holds what is reserved or billed: a checked booking (a reservation) books
#   `amount` on every budget or, when one has no room, on none. An unchecked one (a correction,
#   any sign) is always booked, never below zero.
# - The billed counter holds only what calls billed (corrections add `billed`): only it warns, so
#   estimates of calls still running never do. A budget whose billed total reaches warn_at sets
#   its flag once per period; the reply lists the budgets whose flag this call set.
_BOOK = """
local amount = tonumber(ARGV[1])
local billed = tonumber(ARGV[2])
local n = tonumber(ARGV[3])
local check = ARGV[4] == '1'
local used = {}
for i = 1, n do
  used[i] = tonumber(redis.call('GET', KEYS[i]) or '0')
  if check and used[i] + amount > tonumber(ARGV[3 * i + 2]) then
    return {0, i}
  end
end
local reply = {1}
for i = 1, n do
  local expire_at = tonumber(ARGV[3 * i + 3])
  redis.call('SET', KEYS[i], math.max(0, used[i] + amount), 'EXAT', expire_at)
  if not check then
    local total = redis.call('INCRBY', KEYS[2 * n + i], billed)
    redis.call('EXPIREAT', KEYS[2 * n + i], expire_at)
    if total >= tonumber(ARGV[3 * i + 4]) and redis.call('SET', KEYS[n + i], '1', 'NX', 'EXAT', expire_at) then
      table.insert(reply, i)
    end
  end
end
return reply
"""


@dataclass(frozen=True)
class Budget:
    """One ceiling for one period: `key` names the subject and the period."""

    name: BudgetName
    key: str
    limit: int
    period_end: datetime
    warn_at: int

    def __post_init__(self) -> None:
        if self.limit < 0 or self.warn_at < 0:
            raise ValueError("budget limits are non-negative")


@dataclass(frozen=True)
class Reservation:
    budgets: tuple[Budget, ...]
    tokens: int


class QuotaExhausted(Exception):
    """A budget has no room for the estimate: the call is not made."""

    def __init__(self, budget: Budget) -> None:
        super().__init__(f"quota exhausted: {budget.name}")
        self.budget = budget


class LedgerUnavailable(ProviderError):
    """Redis could not answer: no call goes out (fail closed, SEC-065). A QUOTA kind, so a chat
    answer degrades like a full budget and no provider fault is counted; but transient, so a
    background job retries it instead of failing as over quota."""

    def __init__(self, provider: str) -> None:
        super().__init__(ProviderErrorKind.QUOTA, provider, "ledger unavailable")


# Kinds the provider answers before doing any work: such a refusal bills nothing.
_NOT_BILLED = frozenset(
    {ProviderErrorKind.RATE_LIMITED, ProviderErrorKind.BAD_REQUEST, ProviderErrorKind.AUTH, ProviderErrorKind.QUOTA}
)


def billed_on_error(error: ProviderError, estimate: int) -> int:
    """What a failed call billed: its reported count; nothing for a refusal before any work
    (429, 4xx); else unknown (a timeout, a 5xx, a cut stream): the estimate, never zero."""
    count = billed(error.usage)
    if count is not None:
        return count
    if error.kind in _NOT_BILLED and not error.partial:
        return 0
    return estimate


class TokenLedger:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._book = redis.register_script(_BOOK)

    async def reserve(self, budgets: Sequence[Budget], tokens: int) -> Reservation:
        """Book `tokens` on every budget, or on none. Raise QuotaExhausted when one has no
        room, LimiterUnavailable when Redis cannot answer (fail closed)."""
        if tokens < 1:
            raise ValueError("a reservation books at least one token")
        reply = await self._run(budgets, tokens, 0, check=True)
        if reply[0] == 0:
            raise QuotaExhausted(budgets[int(reply[1]) - 1])
        return Reservation(tuple(budgets), tokens)

    async def settle(self, reservation: Reservation, billed: int) -> list[Budget]:
        """Correct a reservation to the tokens billed (more, fewer or the same). Returns the
        budgets whose warning share the billed total passed first in their period."""
        if billed < 0:
            raise ValueError("billed tokens are non-negative")
        reply = await self._run(reservation.budgets, billed - reservation.tokens, billed, check=False)
        return [reservation.budgets[int(i) - 1] for i in reply[1:]]

    async def usage(self, budget: Budget) -> tuple[int, int]:
        """(booked, billed) on `budget` in its period so far, for the panel: booked is what the
        gate counts (billed plus reservations in flight), billed what calls billed. Raise
        LimiterUnavailable when Redis cannot answer."""
        keys = [KEY_PREFIX + budget.key, KEY_PREFIX + "billed:" + budget.key]
        booked, billed_now = await call_redis("quota_read", self._redis.mget(keys))
        return _count(booked), _count(billed_now)

    async def _run(self, budgets: Sequence[Budget], amount: int, billed: int, *, check: bool) -> list[Any]:
        if not budgets:
            raise ValueError("a booking needs at least one budget")
        keys = (
            [KEY_PREFIX + b.key for b in budgets]
            + [KEY_PREFIX + "warned:" + b.key for b in budgets]
            + [KEY_PREFIX + "billed:" + b.key for b in budgets]
        )
        args: list[Any] = [amount, billed, len(budgets), "1" if check else "0"]
        for b in budgets:
            args += [b.limit, int((b.period_end + _GRACE).timestamp()), b.warn_at]
        return await call_redis("quota_book", self._book(keys=keys, args=args))


def _count(value: object) -> int:
    try:
        return max(0, int(value or 0))  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0


# --- budgets of one call ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QuotaSettings:
    platform_daily: int
    institution_monthly: int  # when the institution row sets none (0)
    bot_daily: int
    bot_daily_max: int
    warn_percent: int
    zone: str

    @classmethod
    def from_settings(cls, settings: Any) -> QuotaSettings:
        return cls(
            platform_daily=settings.quota_platform_daily_tokens,
            institution_monthly=settings.quota_institution_monthly_tokens,
            bot_daily=settings.quota_bot_daily_tokens,
            bot_daily_max=settings.quota_bot_daily_tokens_max,
            warn_percent=settings.quota_warn_percent,
            zone=settings.content_timezone,
        )


@dataclass(frozen=True)
class QuotaScope:
    """Who pays for the calls made inside `metered(scope)`."""

    institution_id: str
    bot_id: str
    institution_monthly: int = 0  # the institution row's monthly_token_budget; 0 = the platform default
    bot_settings: Mapping[str, Any] | None = None
    # A bot day of its own for work that is not the chat (the publish gate, #131): it must not use
    # up the allowance students' answers draw on. Empty: the chat's bucket.
    bot_bucket: str = ""
    bot_daily: int = 0  # that bucket's limit; 0 = as the chat's (the bot's setting, capped)


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def budgets_for(scope: QuotaScope, settings: QuotaSettings, now: datetime) -> list[Budget]:
    """The platform's day, the institution's month and the bot's day, in the content zone."""
    tz = _zone(settings.zone)
    local = now.astimezone(tz)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)  # wall-clock arithmetic: the next local midnight
    month_start = day_start.replace(day=1)
    month_end = (month_start + timedelta(days=32)).replace(day=1)
    day, month = local.strftime("%Y-%m-%d"), local.strftime("%Y-%m")
    bot_own = _positive_int((scope.bot_settings or {}).get("daily_token_budget"))
    bot_limit = _positive_int(scope.bot_daily) or min(bot_own or settings.bot_daily, settings.bot_daily_max)
    bucket = f":{scope.bot_bucket}" if scope.bot_bucket else ""
    institution_limit = _positive_int(scope.institution_monthly) or settings.institution_monthly

    def budget(name: BudgetName, key: str, limit: int, end: datetime) -> Budget:
        return Budget(name, key, limit, end.astimezone(UTC), math.ceil(limit * settings.warn_percent / 100))

    return [
        budget("platform", f"platform:{day}", settings.platform_daily, day_end),
        budget("institution", f"institution:{scope.institution_id}:{month}", institution_limit, month_end),
        budget("bot", f"bot:{scope.bot_id}{bucket}:{day}", bot_limit, day_end),
    ]


# --- estimates -------------------------------------------------------------------------------------


def text_tokens(texts: Sequence[str]) -> int:
    return max(1, math.ceil(sum(len(t) for t in texts) / CHARS_PER_TOKEN))


def estimate_llm(request: LLMRequest) -> int:
    """Input from the prompt's length, output at its ceiling: the most the call can bill."""
    return text_tokens([request.system, *(m.text for m in request.messages)]) + request.config.max_output_tokens


def billed(usage: object | None) -> int | None:
    if isinstance(usage, TokenUsage):
        return max(0, usage.input_tokens) + max(0, usage.output_tokens)
    return None


# --- metering --------------------------------------------------------------------------------------


class BudgetNotifier(Protocol):
    async def warn(self, scope: QuotaScope, budget: Budget) -> None: ...


_scope: contextvars.ContextVar[QuotaScope | None] = contextvars.ContextVar("quota_scope", default=None)


@contextlib.contextmanager
def metered(scope: QuotaScope) -> Iterator[None]:
    """Calls made inside are booked on `scope`'s budgets."""
    token = _scope.set(scope)
    try:
        yield
    finally:
        _scope.reset(token)


class QuotaMeter:
    """Reserves before a call and settles after it, for the scope of the current context. A
    call outside any scope is refused: no paid call goes out without a budget."""

    def __init__(
        self,
        ledger: TokenLedger,
        settings: QuotaSettings,
        clock: Callable[[], datetime],
        notifier: BudgetNotifier | None = None,
    ) -> None:
        self._ledger = ledger
        self._settings = settings
        self._clock = clock
        self._notifier = notifier
        self._pending: set[asyncio.Task[None]] = set()

    async def reserve(self, provider: str, tokens: int) -> tuple[QuotaScope, Reservation]:
        scope = _scope.get()
        if scope is None:
            logger.error("quota_no_scope provider=%s", provider)
            raise ProviderError(ProviderErrorKind.QUOTA, provider, "no quota scope")
        try:
            reservation = await self._ledger.reserve(budgets_for(scope, self._settings, self._clock()), tokens)
        except QuotaExhausted as exc:
            logger.warning("quota_exhausted budget=%s provider=%s", exc.budget.name, provider)
            raise ProviderError(ProviderErrorKind.QUOTA, provider, f"budget {exc.budget.name}") from None
        except LimiterUnavailable:
            raise LedgerUnavailable(provider) from None
        return scope, reservation

    async def settle(self, scope: QuotaScope, reservation: Reservation, tokens: int) -> None:
        """Correct the booking; runs to its end even when the caller is cancelled (a client
        that leaves still pays for what was billed)."""
        task = asyncio.ensure_future(self._settle(scope, reservation, tokens))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        await asyncio.shield(task)

    async def _settle(self, scope: QuotaScope, reservation: Reservation, tokens: int) -> None:
        try:
            crossed = await self._ledger.settle(reservation, tokens)
        except Exception as exc:  # the call is done: a failed correction leaves the estimate booked
            logger.error("quota_settle_failed error=%s", type(exc).__name__)
            return
        self._warn(scope, crossed)

    def _warn(self, scope: QuotaScope, crossed: list[Budget]) -> None:
        for budget in crossed:
            logger.warning("quota_warning budget=%s", budget.name)
            if self._notifier is not None:
                task = asyncio.ensure_future(self._notify(scope, budget))
                self._pending.add(task)
                task.add_done_callback(self._pending.discard)

    async def _notify(self, scope: QuotaScope, budget: Budget) -> None:
        try:
            await self._notifier.warn(scope, budget)  # type: ignore[union-attr]
        except Exception as exc:  # best effort: the flag is set, the warning is logged
            logger.error("quota_notice_failed budget=%s error=%s", budget.name, type(exc).__name__)

    async def drain(self) -> None:
        """Wait for corrections and notices still running (shutdown, tests). Both catch their
        own errors, so an error here is a bug and is raised."""
        while self._pending:
            await asyncio.gather(*list(self._pending))


class MeteredLLM(LLMProvider):
    """An LLM whose every call is booked on the current scope's budgets."""

    def __init__(self, inner: LLMProvider, meter: QuotaMeter) -> None:
        self._inner = inner
        self._meter = meter
        self.name = inner.name
        self.model_id = inner.model_id

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:  # type: ignore[override]
        estimate = estimate_llm(request)
        scope, reservation = await self._meter.reserve(self.name, estimate)
        charged: int | None = None
        try:
            async for event in self._inner.stream(request):
                if isinstance(event, Finished):
                    charged = billed(event.usage)
                yield event
        except ProviderError as exc:
            charged = billed_on_error(exc, estimate)
            raise
        finally:
            # Unknown usage (none reported, an error without a count, a client that left) keeps
            # the estimate: never zero.
            await self._meter.settle(scope, reservation, estimate if charged is None else charged)


class MeteredEmbedding(EmbeddingProvider):
    """An embedding provider whose every call is booked; the provider reports no usage, so the
    estimate is what is booked."""

    def __init__(self, inner: EmbeddingProvider, meter: QuotaMeter) -> None:
        self._inner = inner
        self._meter = meter
        self.name = inner.name
        self.model_id = inner.model_id
        self.dim = inner.dim
        self.max_batch = inner.max_batch

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[Vector]:
        estimate = text_tokens(texts)
        scope, reservation = await self._meter.reserve(self.name, estimate)
        charged = estimate  # no usage is reported: the estimate stands, unless refused unbilled
        try:
            return await self._inner.embed(texts, task)
        except ProviderError as exc:
            charged = billed_on_error(exc, estimate)
            raise
        finally:
            await self._meter.settle(scope, reservation, charged)

