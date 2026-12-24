# covers: OPS-042, SEC-065
"""The LLM provider's per-minute limits against real Redis: shared by every caller, both limits
held under concurrency, a refused call sends nothing and books no budget, Redis down refuses."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.providers.base import ProviderErrorKind
from app.providers.fakes import FakeLLM
from app.providers.llm import GenerationConfig, LLMMessage, LLMRequest
from app.services.gate.runner import spent_budget
from app.services.limits.provider_rate import (
    ProviderLimits,
    ProviderRateLimited,
    ProviderRateLimiter,
    RateLimitedLLM,
)
from app.services.limits.quota import (
    MeteredLLM,
    QuotaExhausted,
    QuotaMeter,
    QuotaScope,
    QuotaSettings,
    TokenLedger,
    estimate_llm,
    metered,
)

pytestmark = pytest.mark.redis


def request(max_out: int = 100) -> LLMRequest:
    return LLMRequest(system="sys", messages=(LLMMessage("user", "Yaz okulu ne zaman?"),), config=GenerationConfig(max_output_tokens=max_out))


def clock_at(minute: int):
    # A minute of its own per test (no key shared with another test or run).
    base = datetime(2099, 1, 1, tzinfo=UTC) + timedelta(minutes=uuid.uuid4().int % 10**6)
    return lambda: base + timedelta(minutes=minute, seconds=30)


async def test_the_request_limit_holds_under_concurrency(redis_client) -> None:
    limiter = ProviderRateLimiter(redis_client, ProviderLimits(5, 10**9), clock=clock_at(0))
    provider = f"p{uuid.uuid4().hex}"
    results = await asyncio.gather(*(limiter.acquire(provider, 10) for _ in range(20)), return_exceptions=True)
    assert sum(r is None for r in results) == 5
    refused = [r for r in results if r is not None]
    assert all(isinstance(r, ProviderRateLimited) and r.limit == "requests" for r in refused)


async def test_the_token_limit_holds_and_a_new_minute_has_room(redis_client) -> None:
    provider = f"p{uuid.uuid4().hex}"
    first = clock_at(0)
    limiter = ProviderRateLimiter(redis_client, ProviderLimits(1000, 100), clock=first)
    await limiter.acquire(provider, 60)
    with pytest.raises(ProviderRateLimited) as refused:
        await limiter.acquire(provider, 41)
    assert refused.value.limit == "tokens" and refused.value.kind is ProviderErrorKind.QUOTA
    await limiter.acquire(provider, 40)  # exactly the limit
    later = ProviderRateLimiter(redis_client, ProviderLimits(1000, 100), clock=lambda: first() + timedelta(minutes=1))
    await later.acquire(provider, 100)


async def test_a_call_larger_than_the_minute_never_passes(redis_client) -> None:
    limiter = ProviderRateLimiter(redis_client, ProviderLimits(10, 50), clock=clock_at(0))
    with pytest.raises(ProviderRateLimited):
        await limiter.acquire(f"p{uuid.uuid4().hex}", 51)


async def test_a_refused_call_reaches_no_provider(redis_client) -> None:
    llm = FakeLLM()
    limited = RateLimitedLLM(llm, ProviderRateLimiter(redis_client, ProviderLimits(1, 10**9), clock=clock_at(0)))
    limited.name = f"p{uuid.uuid4().hex}"
    await limited.generate(request())
    with pytest.raises(ProviderRateLimited):
        await limited.generate(request())
    assert len(llm.calls) == 1


async def test_the_booked_tokens_are_the_ledger_estimate(redis_client) -> None:
    req = request(max_out=300)
    estimate = estimate_llm(req)
    limited = RateLimitedLLM(FakeLLM(), ProviderRateLimiter(redis_client, ProviderLimits(100, estimate), clock=clock_at(0)))
    limited.name = f"p{uuid.uuid4().hex}"
    await limited.generate(req)
    with pytest.raises(ProviderRateLimited):
        await limited.generate(request(max_out=50))


async def test_redis_s_own_clock_names_the_minute(redis_client) -> None:
    # Production: no clock is passed; the script reads Redis's TIME.
    limiter = ProviderRateLimiter(redis_client, ProviderLimits(2, 10**9))
    provider = f"p{uuid.uuid4().hex}"
    await limiter.acquire(provider, 1)
    await limiter.acquire(provider, 1)
    try:
        await limiter.acquire(provider, 1)
    except ProviderRateLimited as refused:
        assert refused.limit == "requests" and 0 < refused.retry_after_ms <= 60_000
    else:  # the two first calls fell in two minutes: the third has room, which is right too
        pass


def _meter(redis_client, bot_daily: int) -> QuotaMeter:
    quota = QuotaSettings(platform_daily=10**9, institution_monthly=10**9, bot_daily=bot_daily, bot_daily_max=10**9, warn_percent=80, zone="UTC")
    return QuotaMeter(TokenLedger(redis_client), quota, lambda: datetime(2099, 1, 1, tzinfo=UTC) + timedelta(days=uuid.uuid4().int % 10**5))


async def test_a_call_the_budget_refuses_takes_no_place_in_the_shared_minute(redis_client) -> None:
    limiter = ProviderRateLimiter(redis_client, ProviderLimits(1, 10**9), clock=clock_at(0))
    llm = FakeLLM()
    inner = RateLimitedLLM(llm, limiter)
    inner.name = f"p{uuid.uuid4().hex}"
    spent = MeteredLLM(inner, _meter(redis_client, bot_daily=1))
    with metered(QuotaScope(institution_id=uuid.uuid4().hex, bot_id=uuid.uuid4().hex)):
        with pytest.raises(Exception):  # the bot's own budget refuses
            await spent.generate(request())
    other = MeteredLLM(inner, _meter(redis_client, bot_daily=10**6))
    with metered(QuotaScope(institution_id=uuid.uuid4().hex, bot_id=uuid.uuid4().hex)):
        await other.generate(request())  # the minute's only request is still there for another tenant
    assert len(llm.calls) == 1


async def test_a_call_the_minute_refuses_settles_its_budget_at_zero(redis_client) -> None:
    limiter = ProviderRateLimiter(redis_client, ProviderLimits(1, 10**9), clock=clock_at(0))
    inner = RateLimitedLLM(FakeLLM(), limiter)
    inner.name = f"p{uuid.uuid4().hex}"
    settled: list[int] = []

    class Recording(TokenLedger):
        async def settle(self, reservation, billed):
            settled.append(billed)
            return await super().settle(reservation, billed)

    meter = _meter(redis_client, bot_daily=10**6)
    meter._ledger = Recording(redis_client)
    llm = MeteredLLM(inner, meter)
    with metered(QuotaScope(institution_id=uuid.uuid4().hex, bot_id=uuid.uuid4().hex)):
        await llm.generate(request())
        with pytest.raises(ProviderRateLimited):
            await llm.generate(request())
    await meter.drain()
    assert settled[-1] == 0 and settled[0] > 0


class _Scripted:
    """A limiter that refuses `full` times, then books."""

    def __init__(self, full: int, limit: str = "tokens") -> None:
        self.full, self.limit, self.calls = full, limit, 0

    async def acquire(self, provider: str, tokens: int) -> None:
        self.calls += 1
        if self.calls <= self.full:
            raise ProviderRateLimited(provider, self.limit, 1_500)


async def test_a_background_job_waits_out_a_full_minute_and_the_chat_does_not() -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    llm = FakeLLM()
    waiting = RateLimitedLLM(llm, _Scripted(full=2), waits=3, sleep=sleep)  # type: ignore[arg-type]
    await waiting.generate(request())
    assert len(llm.calls) == 1 and len(slept) == 2 and all(1.5 <= s < 2 for s in slept)
    with pytest.raises(ProviderRateLimited):
        await RateLimitedLLM(FakeLLM(), _Scripted(full=5), waits=3, sleep=sleep).generate(request())  # type: ignore[arg-type]
    slept.clear()
    with pytest.raises(ProviderRateLimited):
        await RateLimitedLLM(FakeLLM(), _Scripted(full=1), sleep=sleep).generate(request())  # type: ignore[arg-type]
    assert slept == []  # the chat's default: no wait
    with pytest.raises(ProviderRateLimited):
        await RateLimitedLLM(FakeLLM(), _Scripted(full=1, limit="unavailable"), waits=3, sleep=sleep).generate(request())  # type: ignore[arg-type]
    assert slept == []  # Redis down is never waited for


class _DownRedis:
    def register_script(self, _script):
        async def run(**_kwargs):
            raise ConnectionError("redis down")

        return run


async def test_redis_down_refuses_the_call() -> None:
    llm = FakeLLM()
    limited = RateLimitedLLM(llm, ProviderRateLimiter(_DownRedis(), ProviderLimits(10, 10**6)))  # type: ignore[arg-type]
    with pytest.raises(ProviderRateLimited) as refused:
        await limited.generate(request())
    assert refused.value.limit == "unavailable" and llm.calls == []


def test_the_publish_gate_reads_a_full_minute_as_an_outage_not_a_spent_budget() -> None:
    assert not spent_budget(ProviderRateLimited("gemini", "tokens"))
    assert spent_budget(QuotaExhausted.__new__(QuotaExhausted))


def test_limits_must_be_positive() -> None:
    with pytest.raises(ValueError):
        ProviderLimits(0, 10)
    with pytest.raises(ValueError):
        ProviderLimits(10, 0)


# The fixture is read-only configuration; each example books under a provider key of its own.
@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(st.integers(min_value=1, max_value=60), min_size=1, max_size=15), st.integers(min_value=1, max_value=8), st.integers(min_value=1, max_value=200))
def test_booked_calls_never_exceed_either_limit(redis_settings, calls: list[int], rpm: int, tpm: int) -> None:
    from app.redis_client import create_redis

    async def run() -> None:
        redis = create_redis(redis_settings)
        try:
            limiter = ProviderRateLimiter(redis, ProviderLimits(rpm, tpm), clock=clock_at(0))
            provider = f"p{uuid.uuid4().hex}"
            passed: list[int] = []
            for tokens in calls:
                try:
                    await limiter.acquire(provider, tokens)
                    passed.append(tokens)
                except ProviderRateLimited:
                    pass
            assert len(passed) <= rpm and sum(passed) <= tpm
            # Greedy in order: a call is refused only when it would not fit.
            used, count = 0, 0
            for tokens in calls:
                if count + 1 <= rpm and used + tokens <= tpm:
                    used, count = used + tokens, count + 1
            assert (count, used) == (len(passed), sum(passed))
        finally:
            await redis.aclose()

    asyncio.run(run())
