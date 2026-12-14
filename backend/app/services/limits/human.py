"""Human check before a widget session opens (SEC-064).

`HumanGate.require` accepts a captcha token once: it claims the token in Redis before asking
the verifier, so a token replayed (concurrently or later) is refused even if the verifier would
still accept it. Every doubt refuses: a bad, expired or reused token, a token solved for another
action or on a page other than the platform's chat page, and a verifier that cannot be reached
(`human_check_failed`). The chat UI always runs in the hosted iframe (SEC-092, API-031), so a
real token is solved on the chat origin; which site embeds the widget is SEC-092's check. Redis down refuses with 503 like every other limit (SEC-065).

A widget's mode says how the client shows the challenge: `invisible` (the default; Turnstile
decides) or `always` (a platform admin's switch for suspicious traffic: an interactive
challenge every time). The server checks the token the same way in both.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Collection, Mapping
from typing import Any, Literal

import httpx
from redis.asyncio import Redis

from app.errors import ProblemError
from app.providers.base import ProviderError
from app.providers.human_check import HumanCheck
from app.services.limits.base import call_redis

logger = logging.getLogger(__name__)

KEY_PREFIX = "hc:used:"
# A Turnstile token lives 300 s; a claim kept a little longer covers clock skew.
TOKEN_TTL_S = 330
MAX_TOKEN_CHARS = 2048

HumanCheckMode = Literal["invisible", "always"]
MODE_SETTING = "human_check_mode"


class HumanCheckFailed(ProblemError):
    def __init__(self) -> None:
        super().__init__(403, "human_check_failed")


def human_check_mode(widget_settings: Mapping[str, Any] | None) -> HumanCheckMode:
    """`always` only when the admin set it; anything else is the default."""
    return "always" if (widget_settings or {}).get(MODE_SETTING) == "always" else "invisible"


def _host_of(origin: str) -> str:
    """The comparable host of an origin or of a reported hostname: no scheme, user, port, path
    or IPv6 brackets, lowercase, no trailing dot. Exact hosts only: a wildcard matches nothing."""
    text = origin.strip()
    if text.count(":") > 1 and "[" not in text and "://" not in text:
        text = f"[{text}]"  # a bare IPv6 address, as a verifier reports it
    try:
        host = httpx.URL(text if "://" in text else "https://" + text).host
    except (httpx.InvalidURL, ValueError, TypeError):
        return ""
    return host.lower().rstrip(".")


class HumanGate:
    def __init__(self, check: HumanCheck, redis: Redis) -> None:
        self._check = check
        self._redis = redis

    async def require(
        self, token: str, *, action: str, remote_ip: str | None, chat_origins: Collection[str]
    ) -> None:
        """Return when `token` proves a human on one of `chat_origins` (the platform's hosted
        chat page: `Settings.public_chat_origin`) for `action`; raise HumanCheckFailed (403)
        otherwise, LimiterUnavailable (503) when Redis cannot answer."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS or not token.isascii():
            raise HumanCheckFailed()
        digest = hashlib.sha256(token.encode()).hexdigest()
        claimed = await call_redis("human_check", self._redis.set(KEY_PREFIX + digest, "1", nx=True, ex=TOKEN_TTL_S))
        if not claimed:
            logger.warning("human_check_refused reason=reused")
            raise HumanCheckFailed()
        try:
            result = await self._check.verify(token, action=action, remote_ip=remote_ip)
        except BaseException as error:
            # The verifier could not judge (unreachable, confused, a bug, or the request was
            # cancelled): the token is released, so the widget may retry it instead of solving a
            # new challenge. The release runs to its end even under cancellation.
            await asyncio.shield(self._release(digest))
            if not isinstance(error, Exception):
                raise
            kind = error.kind.value if isinstance(error, ProviderError) else type(error).__name__
            logger.error("human_check_unavailable kind=%s", kind)
            raise HumanCheckFailed() from None
        if not result.ok:
            logger.warning("human_check_refused reason=%s", result.reason or "unknown")
            raise HumanCheckFailed()
        hosts = {_host_of(o) for o in chat_origins} - {""}
        if _host_of(result.hostname) not in hosts:
            logger.warning("human_check_refused reason=hostname")
            raise HumanCheckFailed()

    async def _release(self, digest: str) -> None:
        try:
            await self._redis.delete(KEY_PREFIX + digest)
        except Exception as error:  # the claim then expires on its own; the refusal stands
            logger.warning("human_check_release_failed error=%s", type(error).__name__)
