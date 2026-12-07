"""Purpose-bound subkeys derived from one master secret (HKDF, RFC 5869).

A key derived for one purpose is never used for another: the access-token
MAC key and the IP-hash key come from SESSION_SECRET with different `info`
labels, so neither output helps forge or invert the other.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.config import Settings

logger = logging.getLogger(__name__)

HASH_LEN = 32

ACCESS_TOKEN_PURPOSE = "justbot/panel-access-token/v1"
IP_HASH_PURPOSE = "justbot/ip-hash/v1"
LOGIN_THROTTLE_PURPOSE = "justbot/login-throttle/v1"


class MissingSecretError(ValueError):
    """A master secret needed to derive keys is empty."""


def hkdf_sha256(ikm: bytes, *, info: bytes, salt: bytes = b"", length: int = HASH_LEN) -> bytes:
    """HKDF-Extract then HKDF-Expand with SHA-256 (RFC 5869 §2)."""
    if not 0 < length <= 255 * HASH_LEN:
        raise ValueError("HKDF output length out of range")
    prk = hmac.new(salt or b"\x00" * HASH_LEN, ikm, hashlib.sha256).digest()
    output = b""
    block = b""
    counter = 1
    while len(output) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        output += block
        counter += 1
    return output[:length]


def resolve_session_secret(settings: Settings) -> str:
    """SESSION_SECRET, or in local/test only a per-call ephemeral one when it is unset.

    Outside local/test an empty secret never gets here: Settings refuses weak secrets.
    Call once per process and share the result, so all derived keys agree.
    """
    from app.config import Environment

    secret = settings.session_secret.get_secret_value()
    if not secret and settings.justbot_env in (Environment.LOCAL, Environment.TEST):
        logger.warning("session_secret_missing using_ephemeral_key=true")
        return secrets.token_urlsafe(48)
    return secret


def derive_key(master_secret: str, purpose: str) -> bytes:
    if not master_secret:
        raise MissingSecretError("master secret is empty")
    return hkdf_sha256(master_secret.encode("utf-8"), info=purpose.encode("ascii"))


class IpHasher:
    """Keyed HMAC of a client IP; the raw address is never stored (SEC-046 issue acceptance)."""

    def __init__(self, key: bytes) -> None:
        self._key = key

    def __call__(self, ip: str | None) -> str | None:
        if not ip:
            return None
        return hmac.new(self._key, ip.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()
