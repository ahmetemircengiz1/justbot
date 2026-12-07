"""TOTP (RFC 6238 over RFC 4226), encrypted secret storage and recovery codes (SEC-044).

- Codes: HMAC-SHA1, 6 digits, 30-second steps, accepted within +/-1 step for
  clock drift. The caller records the accepted step so it is never accepted
  again (replay protection, done atomically in the database).
- Secrets at rest: AES-256-GCM under a purpose-bound key from
  TOTP_ENCRYPTION_KEY; the user id is authenticated data, so a ciphertext
  copied onto another user's row does not decrypt.
- Recovery codes: 10 single-use codes of 50 random bits, stored only as a
  keyed HMAC (a database leak alone does not allow offline guessing).

Implemented on the standard library and `cryptography` only; checked against
the RFC test vectors in the tests.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
import uuid
from urllib.parse import quote, urlencode

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

DIGITS = 6
STEP_SECONDS = 30
DRIFT_STEPS = 1
SECRET_BYTES = 20
ISSUER = "justbot"

RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ0123456789"  # 32 symbols, no I/L/O/U
_RECOVERY_GROUP = 5
_RECOVERY_LENGTH = 10

_BOX_VERSION = b"\x01"
_NONCE_BYTES = 12


def new_secret() -> bytes:
    return secrets.token_bytes(SECRET_BYTES)


def secret_base32(secret: bytes) -> str:
    return base64.b32encode(secret).decode("ascii").rstrip("=")


def provisioning_uri(secret: bytes, account: str) -> str:
    label = quote(f"{ISSUER}:{account}", safe="@")
    query = urlencode(
        {"secret": secret_base32(secret), "issuer": ISSUER, "algorithm": "SHA1", "digits": DIGITS, "period": STEP_SECONDS}
    )
    return f"otpauth://totp/{label}?{query}"


def hotp(secret: bytes, counter: int, digits: int = DIGITS) -> str:
    """RFC 4226 §5.3: dynamic truncation of HMAC-SHA1(secret, counter)."""
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10**digits)).zfill(digits)


def step_at(unix_seconds: float) -> int:
    return int(unix_seconds // STEP_SECONDS)


def matching_step(secret: bytes, code: str, unix_seconds: float) -> int | None:
    """The step (within the drift window) whose code equals `code`, else None.

    Every candidate is compared in constant time and all are checked, so the
    timing does not tell which step matched. Newest match wins.
    """
    if not (isinstance(code, str) and len(code) == DIGITS and code.isascii() and code.isdigit()):
        return None
    now_step = step_at(unix_seconds)
    found = None
    for step in range(now_step - DRIFT_STEPS, now_step + DRIFT_STEPS + 1):
        if step >= 0 and hmac.compare_digest(hotp(secret, step), code):
            found = step
    return found


class SecretBox:
    """AES-256-GCM for TOTP secrets, bound to the owning user id."""

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("SecretBox needs a 32-byte key")
        self._aead = AESGCM(key)

    @staticmethod
    def _aad(user_id: uuid.UUID) -> bytes:
        return b"justbot/totp-secret/v1|" + user_id.bytes

    def seal(self, user_id: uuid.UUID, secret: bytes) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        return _BOX_VERSION + nonce + self._aead.encrypt(nonce, secret, self._aad(user_id))

    def open(self, user_id: uuid.UUID, sealed: bytes | None) -> bytes | None:
        """The secret, or None if the blob is missing, malformed, tampered or not this user's."""
        if not sealed or len(sealed) < 1 + _NONCE_BYTES + 16 or sealed[:1] != _BOX_VERSION:
            return None
        nonce, body = sealed[1 : 1 + _NONCE_BYTES], sealed[1 + _NONCE_BYTES :]
        try:
            return self._aead.decrypt(nonce, body, self._aad(user_id))
        except InvalidTag:
            return None


def new_recovery_codes() -> list[str]:
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_LENGTH))
        codes.append(f"{raw[:_RECOVERY_GROUP]}-{raw[_RECOVERY_GROUP:]}")
    return codes


def normalize_recovery_code(code: str) -> str | None:
    """Uppercase, separators removed; None unless it has the exact code shape."""
    if not isinstance(code, str) or len(code) > 32:
        return None
    cleaned = "".join(c for c in code if c not in "- ").upper()
    if len(cleaned) != _RECOVERY_LENGTH or any(c not in _RECOVERY_ALPHABET for c in cleaned):
        return None
    return cleaned


def recovery_code_hash(key: bytes, code: str) -> bytes | None:
    normalized = normalize_recovery_code(code)
    if normalized is None:
        return None
    return hmac.new(key, normalized.encode("ascii"), hashlib.sha256).digest()
