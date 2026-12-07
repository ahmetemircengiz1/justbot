# covers: SEC-043, SEC-062, SEC-065, API-004
"""Sliding-window limiter and account lockout against real Redis, with a frozen clock."""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from app.services.limits import AccountLockout, LimiterUnavailable, SlidingWindowLimiter
from app.services.limits.base import LimitDecision

pytestmark = pytest.mark.redis

MINUTE = timedelta(minutes=1)
SCHEDULE = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=60))


@dataclass
class FrozenClock:
    now: datetime = field(default_factory=lambda: datetime(2026, 12, 7, 9, 0, tzinfo=UTC))

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def fresh_key(prefix: str = "t") -> str:
    return f"{prefix}:{secrets.token_hex(8)}"


def lockout(redis_client, clock) -> AccountLockout:
    return AccountLockout(
        redis_client, clock, threshold=5, schedule=SCHEDULE, failure_window=timedelta(hours=24), level_ttl=timedelta(hours=24)
    )


# --- sliding window ---------------------------------------------------------


async def test_eleventh_hit_in_a_minute_is_refused(redis_client) -> None:
    clock = FrozenClock()
    limiter = SlidingWindowLimiter(redis_client, clock)
    key = fresh_key()
    decisions = []
    for _ in range(11):
        decisions.append(await limiter.hit(key, limit=10, window=MINUTE))
        clock.advance(timedelta(seconds=1))
    assert [d.allowed for d in decisions] == [True] * 10 + [False]
    assert [d.remaining for d in decisions[:10]] == list(range(9, -1, -1))
    refused = decisions[-1]
    # The oldest hit (t=0) leaves the window at t=60; the refusal came at t=10.
    assert refused.reset_ms == 50_000
    assert refused.headers() == {
        "RateLimit-Limit": "10",
        "RateLimit-Remaining": "0",
        "RateLimit-Reset": "50",
        "Retry-After": "50",
    }
    assert "Retry-After" not in decisions[0].headers()


async def test_window_slides_rather_than_resetting(redis_client) -> None:
    clock = FrozenClock()
    limiter = SlidingWindowLimiter(redis_client, clock)
    key = fresh_key()
    for _ in range(3):
        assert (await limiter.hit(key, limit=3, window=MINUTE)).allowed
    clock.advance(timedelta(seconds=59, milliseconds=999))
    assert not (await limiter.hit(key, limit=3, window=MINUTE)).allowed
    clock.advance(timedelta(milliseconds=1))
    assert (await limiter.hit(key, limit=3, window=MINUTE)).allowed


async def test_refused_hits_do_not_extend_the_wait(redis_client) -> None:
    clock = FrozenClock()
    limiter = SlidingWindowLimiter(redis_client, clock)
    key = fresh_key()
    assert (await limiter.hit(key, limit=1, window=MINUTE)).allowed
    for _ in range(20):
        clock.advance(timedelta(seconds=2))
        assert not (await limiter.hit(key, limit=1, window=MINUTE)).allowed
    clock.advance(timedelta(seconds=20))
    assert (await limiter.hit(key, limit=1, window=MINUTE)).allowed


async def test_concurrent_hits_never_exceed_the_limit(redis_client) -> None:
    """The check-and-add is one Lua script, so a burst cannot race past the limit."""
    limiter = SlidingWindowLimiter(redis_client, FrozenClock())
    key = fresh_key()
    results = await asyncio.gather(*(limiter.hit(key, limit=10, window=MINUTE) for _ in range(60)))
    assert sum(r.allowed for r in results) == 10


async def test_limiter_refuses_bad_arguments(redis_client) -> None:
    limiter = SlidingWindowLimiter(redis_client, FrozenClock())
    with pytest.raises(ValueError):
        await limiter.hit(fresh_key(), limit=0, window=MINUTE)
    with pytest.raises(ValueError):
        await limiter.hit(fresh_key(), limit=1, window=timedelta(0))


def test_decision_headers_round_up_to_whole_seconds() -> None:
    assert LimitDecision(False, 5, 0, 1).headers()["Retry-After"] == "1"
    assert LimitDecision(False, 5, 0, 1001).headers()["Retry-After"] == "2"
    assert LimitDecision(True, 5, 4, 0).headers()["RateLimit-Reset"] == "1"


# --- fail closed --------------------------------------------------------------


@pytest.fixture
async def dead_redis(redis_settings):
    from app.redis_client import create_redis

    client = create_redis(redis_settings.model_copy(update={"redis_port": 1}))
    yield client
    await client.aclose()


async def test_unreachable_redis_fails_closed(dead_redis) -> None:
    clock = FrozenClock()
    with pytest.raises(LimiterUnavailable) as raised:
        await SlidingWindowLimiter(dead_redis, clock).hit(fresh_key(), limit=10, window=MINUTE)
    assert raised.value.status == 503 and raised.value.code == "service_degraded"
    locks = lockout(dead_redis, clock)
    for call in (locks.locked_for_ms("x"), locks.record_failure("x"), locks.clear("x")):
        with pytest.raises(LimiterUnavailable):
            await call


async def test_wrong_redis_password_fails_closed(redis_settings) -> None:
    from pydantic import SecretStr

    from app.redis_client import create_redis

    client = create_redis(redis_settings.model_copy(update={"redis_password": SecretStr("not-the-password-" + "x" * 20)}))
    try:
        with pytest.raises(LimiterUnavailable):
            await SlidingWindowLimiter(client, FrozenClock()).hit(fresh_key(), limit=10, window=MINUTE)
    finally:
        await client.aclose()


# --- lockout ------------------------------------------------------------------


async def test_fifth_failure_locks_and_the_lock_escalates(redis_client) -> None:
    clock = FrozenClock()
    locks = lockout(redis_client, clock)
    subject = fresh_key("s")
    for expected in SCHEDULE:
        for _ in range(4):
            assert await locks.record_failure(subject) == 0
        assert await locks.locked_for_ms(subject) == 0
        assert await locks.record_failure(subject) == expected.total_seconds() * 1000
        assert await locks.locked_for_ms(subject) == expected.total_seconds() * 1000
        clock.advance(expected - timedelta(milliseconds=1))
        assert await locks.locked_for_ms(subject) == 1
        clock.advance(timedelta(milliseconds=1))
        assert await locks.locked_for_ms(subject) == 0
    # The schedule caps at its last step.
    for _ in range(5):
        await locks.record_failure(subject)
    assert await locks.locked_for_ms(subject) == 60 * 60 * 1000


async def test_failures_during_a_lock_do_not_count(redis_client) -> None:
    clock = FrozenClock()
    locks = lockout(redis_client, clock)
    subject = fresh_key("s")
    for _ in range(5):
        await locks.record_failure(subject)
    for _ in range(20):
        assert await locks.record_failure(subject) > 0
    clock.advance(timedelta(minutes=1))
    # After the first lock, four new failures are still below the threshold.
    for _ in range(4):
        assert await locks.record_failure(subject) == 0


async def test_success_clears_failures_and_level(redis_client) -> None:
    clock = FrozenClock()
    locks = lockout(redis_client, clock)
    subject = fresh_key("s")
    for _ in range(5):
        await locks.record_failure(subject)
    clock.advance(timedelta(minutes=1))
    await locks.clear(subject)
    for _ in range(4):
        await locks.record_failure(subject)
    await locks.clear(subject)
    for _ in range(4):
        assert await locks.record_failure(subject) == 0
    # Level was reset too: the next lock is the first step again.
    assert await locks.record_failure(subject) == 60_000


async def test_level_and_failures_decay_after_a_day(redis_client) -> None:
    clock = FrozenClock()
    locks = lockout(redis_client, clock)
    subject = fresh_key("s")
    for _ in range(5):
        await locks.record_failure(subject)
    clock.advance(timedelta(hours=24))
    for _ in range(4):
        await locks.record_failure(subject)
    clock.advance(timedelta(hours=24))
    # Old failures expired with their window, and the level decayed: one failure, no lock.
    assert await locks.record_failure(subject) == 0
    for _ in range(3):
        await locks.record_failure(subject)
    assert await locks.record_failure(subject) == 60_000


async def test_concurrent_failures_lock_exactly_once(redis_client) -> None:
    locks = lockout(redis_client, FrozenClock())
    subject = fresh_key("s")
    results = await asyncio.gather(*(locks.record_failure(subject) for _ in range(5)))
    assert sorted(results) == [0, 0, 0, 0, 60_000]
