# covers: SEC-065, ARC-011
"""Redis connectivity (auth required) and the task queue shell."""

from __future__ import annotations

import pytest

from app.config import Environment, Settings


@pytest.mark.redis
async def test_redis_requires_password_and_answers_with_it(redis_client, redis_settings) -> None:
    from redis.exceptions import AuthenticationError, ResponseError

    from app.redis_client import create_redis

    assert await redis_client.ping()
    anonymous = create_redis(redis_settings.model_copy(update={"redis_password": redis_settings.redis_password.__class__("")}))
    try:
        with pytest.raises((AuthenticationError, ResponseError)):
            await anonymous.ping()
    finally:
        await anonymous.aclose()


@pytest.mark.redis
async def test_redis_eviction_is_disabled(redis_client) -> None:
    """The quota ledger must never be silently evicted (SEC-063)."""
    policy = await redis_client.config_get("maxmemory-policy")
    assert policy.get(b"maxmemory-policy", policy.get("maxmemory-policy")) in (b"noeviction", "noeviction")


def test_redis_url_quotes_password() -> None:
    s = Settings(
        justbot_env=Environment.TEST, redis_password="p@ss/word:%", redis_host="redis", redis_port=6379, redis_db=0, redis_tls=False
    )
    url = s.redis_url()
    assert url == "redis://:p%40ss%2Fword%3A%25@redis:6379/0"


async def test_heartbeat_task_is_idempotent_echo() -> None:
    from app.workers.tasks import heartbeat

    assert await heartbeat.original_func(41) == 41
    assert heartbeat.task_name == "justbot.heartbeat"


def test_broker_listener_has_no_read_timeout() -> None:
    """BRPOP blocks indefinitely; a finite socket timeout crashed the idle worker every few seconds."""
    from app.workers.broker import broker

    kwargs = broker.connection_pool.connection_kwargs
    assert kwargs.get("socket_timeout") is None
    assert kwargs.get("socket_keepalive") is True
    assert kwargs.get("health_check_interval") == 30
