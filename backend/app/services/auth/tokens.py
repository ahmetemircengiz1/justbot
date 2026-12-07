"""Panel access and refresh tokens (SEC-046).

Format and rationale: docs/kararlar/2026-12-07-panel-erisim-token-bicimi.md.

Access token: `v1.<b64url(payload)>.<b64url(tag)>`, a fixed 48-byte payload
(user id, family id, issued-at, expires-at) authenticated with HMAC-SHA256
under a purpose-bound key. The version prefix fixes the algorithm and key; the
token never chooses them. A valid token only names a session family: every
request still checks that family in the database (SEC-002).

Refresh token: 32 random bytes; only its SHA-256 digest is stored.

Parsers never raise on hostile input; anything malformed is simply invalid.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import math
import re
import secrets
import struct
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

ACCESS_VERSION = "v1"
_PAYLOAD = struct.Struct(">16s16sqq")
_TAG_BYTES = 32
_ACCESS_SHAPE = re.compile(r"v1\.([A-Za-z0-9_-]{64})\.([A-Za-z0-9_-]{43})")
ACCESS_TOKEN_LENGTH = 3 + 64 + 1 + 43

REFRESH_TOKEN_BYTES = 32
_REFRESH_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode_canonical(text: str) -> bytes | None:
    """Decode unpadded base64url; reject any spelling that does not re-encode identically."""
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    return raw if _b64encode(raw) == text else None


@dataclass(frozen=True)
class AccessClaims:
    user_id: uuid.UUID
    family_id: uuid.UUID
    issued_at: datetime
    expires_at: datetime


class AccessTokenCodec:
    def __init__(self, key: bytes) -> None:
        if len(key) < 32:
            raise ValueError("access token key must be at least 32 bytes")
        self._key = key

    def _tag(self, signed_part: str) -> bytes:
        return hmac.new(self._key, signed_part.encode("ascii"), hashlib.sha256).digest()

    def encode(self, claims: AccessClaims) -> str:
        payload = _PAYLOAD.pack(
            claims.user_id.bytes,
            claims.family_id.bytes,
            # Floor and ceil: whole-second encoding never makes issued == expires
            # and never shortens the lifetime the caller asked for.
            math.floor(claims.issued_at.timestamp()),
            math.ceil(claims.expires_at.timestamp()),
        )
        signed_part = f"{ACCESS_VERSION}.{_b64encode(payload)}"
        return f"{signed_part}.{_b64encode(self._tag(signed_part))}"

    def decode(self, token: str | None, *, now: datetime) -> AccessClaims | None:
        """Claims of an authentic, unexpired token; None for anything else."""
        if not isinstance(token, str) or len(token) != ACCESS_TOKEN_LENGTH:
            return None
        match = _ACCESS_SHAPE.fullmatch(token)
        if match is None:
            return None
        payload = _b64decode_canonical(match.group(1))
        tag = _b64decode_canonical(match.group(2))
        if payload is None or tag is None or len(payload) != _PAYLOAD.size or len(tag) != _TAG_BYTES:
            return None
        if not hmac.compare_digest(tag, self._tag(f"{ACCESS_VERSION}.{match.group(1)}")):
            return None
        user_raw, family_raw, issued, expires = _PAYLOAD.unpack(payload)
        if not issued < expires or expires <= now.timestamp():
            return None
        try:
            issued_at = datetime.fromtimestamp(issued, UTC)
            expires_at = datetime.fromtimestamp(expires, UTC)
        except (OverflowError, OSError, ValueError):
            return None
        return AccessClaims(uuid.UUID(bytes=user_raw), uuid.UUID(bytes=family_raw), issued_at, expires_at)


def new_refresh_token() -> tuple[str, bytes]:
    """A fresh refresh token and the digest to store."""
    raw = secrets.token_bytes(REFRESH_TOKEN_BYTES)
    return _b64encode(raw), hashlib.sha256(raw).digest()


def refresh_token_digest(token: str | None) -> bytes | None:
    """Digest of a well-formed refresh token; None for anything malformed."""
    if not isinstance(token, str) or _REFRESH_SHAPE.fullmatch(token) is None:
        return None
    raw = _b64decode_canonical(token)
    if raw is None or len(raw) != REFRESH_TOKEN_BYTES:
        return None
    return hashlib.sha256(raw).digest()
