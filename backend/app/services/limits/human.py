"""Human check before a widget session opens (SEC-064).

`HumanGate.require` accepts a captcha token once: it claims the token in Redis before asking
the verifier, so a token replayed (concurrently or later) is refused even if the verifier would
still accept it. Every doubt refuses: a bad, expired or reused token, a token solved for another
action or on a page outside the widget's origins, and a verifier that cannot be reached
(`human_check_failed`). Redis down refuses with 503 like every other limit (SEC-065).

A widget's mode says how the client shows the challenge: `invisible` (the default; Turnstile
decides) or `always` (a platform admin's switch for suspicious traffic: an interactive
challenge every time). The server checks the token the same way in both.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Collection, Mapping
from typing import Any, Literal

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
    """`https://www.ytu.edu.tr` -> `www.ytu.edu.tr`; a bare host stays as it is."""
    host = origin.split("://", 1)[-1].split("/", 1)[0]
    return host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]", 1)[0] + "]"


class HumanGate:
    def __init__(self, check: HumanCheck, redis: Redis) -> None:
        self._check = check
        self._redis = redis

    async def require(
        self, token: str, *, action: str, remote_ip: str | None, allowed_origins: Collection[str]
    ) -> None:
        """Return when `token` proves a human on one of `allowed_origins` for `action`; raise
        HumanCheckFailed (403) otherwise, LimiterUnavailable (503) when Redis cannot answer."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS or not token.isascii():
            raise HumanCheckFailed()
        digest = hashlib.sha256(token.encode()).hexdigest()
        claimed = await call_redis("human_check", self._redis.set(KEY_PREFIX + digest, "1", nx=True, ex=TOKEN_TTL_S))
        if not claimed:
            logger.warning("human_check_refused reason=reused")
            raise HumanCheckFailed()
        try:
            result = await self._check.verify(token, action=action, remote_ip=remote_ip)
        except ProviderError as error:
            logger.error("human_check_unavailable provider=%s kind=%s", error.provider, error.kind.value)
            raise HumanCheckFailed() from None
        if not result.ok:
            logger.warning("human_check_refused reason=%s", result.reason or "unknown")
            raise HumanCheckFailed()
        hosts = {_host_of(o).lower() for o in allowed_origins}
        if result.hostname.lower() not in hosts:
            logger.warning("human_check_refused reason=hostname")
            raise HumanCheckFailed()
