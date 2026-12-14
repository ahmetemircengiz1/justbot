"""Cloudflare Turnstile adapter for the HumanCheck port (SEC-064, SEC-080).

One `siteverify` call per token through the shared outbound client: https only, allowlisted
host, no redirects, capped response. Turnstile takes the secret in the request body (it has no
header form); the body goes only to that host and the secret never appears in a log line, an
error, its detail or a repr. A bad, expired or reused token is an answer (`ok=False`); an
unreachable or confused verifier is a ProviderError, which the caller turns into a refusal
(fail closed).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import httpx

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.human_check import HumanCheck, HumanCheckResult
from app.services.http import OutboundBlocked, ResponseTooLarge, read_capped

logger = logging.getLogger(__name__)

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
MAX_TOKEN_CHARS = 2048  # the documented ceiling of a Turnstile token
MAX_RESPONSE_BYTES = 16 * 1024

# Turnstile error codes that say the token is bad (the visitor's side): an answer, not a fault.
_TOKEN_ERRORS = {
    "missing-input-response": "missing_token",
    "invalid-input-response": "invalid_token",
    "timeout-or-duplicate": "expired_or_reused",
}
# Our own request or configuration is wrong: an operator must act (and the token is released).
_CONFIG_ERRORS = frozenset({"missing-input-secret", "invalid-input-secret", "bad-request"})


class TurnstileHumanCheck(HumanCheck):
    name = "turnstile"

    def __init__(self, secret: str, client: Callable[[], httpx.AsyncClient]) -> None:
        if not secret:
            raise ValueError("the Turnstile adapter needs a secret key")
        self._secret = secret
        self._client = client

    def __repr__(self) -> str:  # the secret never shows up in a repr, a log or a traceback
        return "TurnstileHumanCheck()"

    async def verify(self, token: str, *, action: str, remote_ip: str | None = None) -> HumanCheckResult:
        if not token or len(token) > MAX_TOKEN_CHARS or not token.isascii():
            return HumanCheckResult(ok=False, reason="invalid_token")
        body: dict[str, str] = {"secret": self._secret, "response": token}
        if remote_ip:
            body["remoteip"] = remote_ip
        try:
            client = self._client()
            request = client.build_request(
                "POST", VERIFY_URL, headers={"content-type": "application/json"}, content=json.dumps(body)
            )
            response = await client.send(request, stream=True)
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "timeout") from None
        except OutboundBlocked:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "outbound blocked") from None
        except ResponseTooLarge:  # a declared length over the client's cap is refused in send()
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "response too large") from None
        except httpx.HTTPError as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from None
        except RuntimeError:  # the outbound client is not started
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "no outbound client") from None
        try:
            raw = await read_capped(response, MAX_RESPONSE_BYTES)
        except ResponseTooLarge:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "response too large") from None
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "timeout") from None
        except httpx.HTTPError as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from None
        finally:
            await response.aclose()
        if response.status_code != 200:
            logger.warning("human_check_call_failed provider=%s status=%d", self.name, response.status_code)
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, f"status {response.status_code}")
        return self._result(raw, action)

    def _result(self, raw: bytes, action: str) -> HumanCheckResult:
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or not isinstance(payload.get("success"), bool):
                raise ValueError("shape")
            codes = payload.get("error-codes") or []
            if not isinstance(codes, list) or not all(isinstance(c, str) for c in codes):
                raise ValueError("codes")
        except (ValueError, TypeError, RecursionError):
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "malformed response") from None
        if not payload["success"]:
            if any(c in _CONFIG_ERRORS for c in codes):
                logger.error("human_check_misconfigured provider=%s", self.name)
                raise ProviderError(ProviderErrorKind.AUTH, self.name, "request or secret rejected")
            for code in codes:
                if code in _TOKEN_ERRORS:
                    return HumanCheckResult(ok=False, reason=_TOKEN_ERRORS[code])
            # "internal-error" or a code we do not know: the verifier could not judge.
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "verifier error")
        # A token minted for another action (another page or form) does not open this one.
        if payload.get("action") != action:
            return HumanCheckResult(ok=False, reason="action_mismatch")
        hostname = payload.get("hostname")
        return HumanCheckResult(ok=True, hostname=hostname if isinstance(hostname, str) else "")
