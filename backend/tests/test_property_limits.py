# covers: SEC-043, SEC-062
"""Property tests: on random request sequences the Redis limiter never lets more
than `limit` hits into any window, and it matches a plain reference model."""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.services.limits import SlidingWindowLimiter

pytestmark = pytest.mark.redis

START = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)

# Each step: wait this many ms, then send this many hits at the same instant.
steps = st.lists(st.tuples(st.integers(min_value=0, max_value=4_000), st.integers(min_value=1, max_value=4)), max_size=40)


class _Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


def _reference(sequence: list[tuple[int, int]], limit: int, window_ms: int) -> list[bool]:
    """The specified behaviour in plain Python: allow iff fewer than `limit` allowed hits lie in (t - window, t]."""
    allowed_at: list[int] = []
    out = []
    t = 0
    for wait, burst in sequence:
        t += wait
        for _ in range(burst):
            live = [a for a in allowed_at if a > t - window_ms]
            ok = len(live) < limit
            if ok:
                allowed_at.append(t)
            out.append(ok)
    return out


async def _run(redis_settings, sequence, limit: int, window_ms: int) -> list[tuple[int, bool]]:
    from app.redis_client import create_redis

    client = create_redis(redis_settings)
    clock = _Clock()
    limiter = SlidingWindowLimiter(client, clock)
    key = f"prop:{secrets.token_hex(8)}"
    results = []
    t = 0
    try:
        for wait, burst in sequence:
            t += wait
            clock.now = START + timedelta(milliseconds=t)
            for _ in range(burst):
                decision = await limiter.hit(key, limit=limit, window=timedelta(milliseconds=window_ms))
                assert 0 <= decision.remaining <= limit
                results.append((t, decision.allowed))
        await client.delete("rl:" + key)
    finally:
        await client.aclose()
    return results


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(sequence=steps, limit=st.integers(min_value=1, max_value=6), window_ms=st.integers(min_value=1, max_value=10_000))
def test_limiter_never_exceeds_limit_in_any_window(redis_client, redis_settings, sequence, limit, window_ms) -> None:
    results = asyncio.run(_run(redis_settings, sequence, limit, window_ms))
    allowed = [t for t, ok in results if ok]
    for i, start in enumerate(allowed):
        in_window = [t for t in allowed[i:] if t < start + window_ms]
        assert len(in_window) <= limit
    assert [ok for _, ok in results] == _reference(sequence, limit, window_ms)
