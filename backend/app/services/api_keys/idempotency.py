"""`Idempotency-Key` on the institution API's writes (API-005): a request sent again within 24
hours gets the first answer instead of running twice.

Kept in Redis per key: the request's fingerprint and its answer. The same header on a different
request is refused; on one still running, 409. A request that failed leaves nothing behind, so it
can be sent again. A file's fingerprint is its name, id and length: its bytes are not read again.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from redis.exceptions import RedisError

from app.errors import ProblemError
from app.services.api_keys.service import KeyPrincipal

logger = logging.getLogger(__name__)

KEEP_SECONDS = 24 * 3600
MAX_HEADER = 255
_RELEASE = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"

Answer = tuple[int, dict[str, Any]]


def fingerprint(*parts: object) -> str:
    return hashlib.sha256(json.dumps([str(p) for p in parts]).encode("ascii")).hexdigest()


def check_header(header: str) -> str:
    if not 1 <= len(header) <= MAX_HEADER or not all("!" <= c <= "~" for c in header):
        raise ProblemError(400, "invalid_request")
    return header


class IdempotentRequests:
    def __init__(self, redis: Any, *, running_seconds: int) -> None:
        """`running_seconds`: longer than any request may take; a crashed one is let go after it."""
        self._redis = redis
        self._running = running_seconds

    async def run(
        self, principal: KeyPrincipal, header: str | None, request: str, work: Callable[[], Awaitable[Answer]]
    ) -> tuple[Answer, bool]:
        """(answer, whether it is a replay)"""
        if header is None:
            return await work(), False
        digest = hashlib.sha256(check_header(header).encode("ascii")).hexdigest()
        key = f"api-idem:{principal.key_id}:{digest}"
        running = json.dumps({"request": request})
        try:
            mine = await self._redis.set(key, running, nx=True, ex=self._running)
            kept = None if mine else await self._redis.get(key)
        except RedisError:
            raise ProblemError(503, "service_degraded") from None
        if not mine:
            if kept is None:  # the other request failed just now
                raise ProblemError(409, "request_in_progress", {"Retry-After": "1"})
            found = json.loads(kept)
            if found["request"] != request:
                raise ProblemError(422, "idempotency_key_reused")
            if "status" not in found:
                raise ProblemError(409, "request_in_progress", {"Retry-After": "5"})
            return (found["status"], found["body"]), True
        try:
            status, body = await work()
        except BaseException:
            await self._quietly(self._redis.eval(_RELEASE, 1, key, running))
            raise
        # The write is done: failing to keep its answer must not turn it into an error. Sent again,
        # it finds the same external id and changes nothing.
        answer = json.dumps({"request": request, "status": status, "body": body})
        await self._quietly(self._redis.set(key, answer, ex=KEEP_SECONDS))
        return (status, body), False

    @staticmethod
    async def _quietly(call: Awaitable[Any]) -> None:
        try:
            await call
        except RedisError as error:
            logger.warning("idempotency_store_failed error=%s", type(error).__name__)
