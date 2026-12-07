"""Shared async Redis client (rate limits, quota ledger, caches).

Limits fail closed when Redis is unreachable (SEC-065): callers treat a
RedisError as "deny", never as "allow".
"""

from __future__ import annotations

from redis.asyncio import Redis

from app.config import Settings


def create_redis(settings: Settings) -> Redis:
    return Redis.from_url(
        settings.redis_url(),
        decode_responses=False,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        health_check_interval=30,
        max_connections=100,
    )


async def redis_ping(client: Redis) -> bool:
    return bool(await client.ping())
