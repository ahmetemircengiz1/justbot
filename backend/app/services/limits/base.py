"""Shared types for the Redis-backed limits."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import TypeVar

from redis.exceptions import RedisError

from app.errors import ProblemError

logger = logging.getLogger(__name__)
T = TypeVar("T")


class LimiterUnavailable(ProblemError):
    """Redis could not answer; the request is refused (fail closed, SEC-065)."""

    def __init__(self) -> None:
        super().__init__(503, "service_degraded", {"Retry-After": "5"})


async def call_redis(operation: str, call: Awaitable[T]) -> T:
    """Await a Redis call; any transport or server error becomes LimiterUnavailable."""
    try:
        return await call
    except (RedisError, OSError, asyncio.TimeoutError) as exc:
        logger.error("limiter_unavailable operation=%s error=%s", operation, type(exc).__name__)
        raise LimiterUnavailable from exc


def seconds_ceil(milliseconds: int) -> int:
    return max(1, math.ceil(milliseconds / 1000))


@dataclass(frozen=True)
class LimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_ms: int

    def headers(self) -> dict[str, str]:
        """RateLimit-* headers (API-004); Retry-After only on refusal."""
        headers = {
            "RateLimit-Limit": str(self.limit),
            "RateLimit-Remaining": str(self.remaining),
            "RateLimit-Reset": str(seconds_ceil(self.reset_ms)),
        }
        if not self.allowed:
            headers["Retry-After"] = str(seconds_ceil(self.reset_ms))
        return headers
