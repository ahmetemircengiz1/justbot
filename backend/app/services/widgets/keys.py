"""Publishable widget keys (`pk_`, SEC-090).

Format: `pk_live_` (production) or `pk_test_` (every other environment), then 24 random base62
characters and a 4-character checksum of them, so a leak scanner (or this module) can tell a
real key from a typo without a database read. Stored as HMAC-SHA256 under a key derived from
KEY_PEPPER; only the first 12 characters are kept to show.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import zlib

from app.config import Environment, Settings
from app.security.keys import derive_key, resolve_secret

PUBLISHABLE_KEY_PURPOSE = "justbot/publishable-key/v1"
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
BODY_LEN = 24
CHECK_LEN = 4
PREFIX_LEN = 12
MAX_KEY_LEN = 64
_SHAPE = re.compile(r"pk_(live|test)_([0-9A-Za-z]{%d})([0-9A-Za-z]{%d})" % (BODY_LEN, CHECK_LEN))


def _checksum(body: str) -> str:
    value = zlib.crc32(body.encode("ascii")) % (len(ALPHABET) ** CHECK_LEN)
    out = []
    for _ in range(CHECK_LEN):
        value, digit = divmod(value, len(ALPHABET))
        out.append(ALPHABET[digit])
    return "".join(reversed(out))


def well_formed(key: str) -> bool:
    """Shape and checksum only; says nothing about whether the key exists."""
    if not isinstance(key, str) or len(key) > MAX_KEY_LEN:
        return False
    match = _SHAPE.fullmatch(key)
    return match is not None and hmac.compare_digest(_checksum(match.group(2)), match.group(3))


class PublishableKeys:
    def __init__(self, hmac_key: bytes, *, live: bool) -> None:
        self._key = hmac_key
        self._mode = "live" if live else "test"

    @classmethod
    def from_settings(cls, settings: Settings) -> PublishableKeys:
        pepper = resolve_secret(settings, "key_pepper")
        return cls(derive_key(pepper, PUBLISHABLE_KEY_PURPOSE), live=settings.justbot_env == Environment.PROD)

    def new(self) -> tuple[str, str, bytes]:
        """A fresh key: (plain key, display prefix, stored hash). The plain key is shown once."""
        body = "".join(secrets.choice(ALPHABET) for _ in range(BODY_LEN))
        key = f"pk_{self._mode}_{body}{_checksum(body)}"
        return key, key[:PREFIX_LEN], self.digest(key)

    def digest(self, key: str) -> bytes:
        return hmac.new(self._key, key.encode("ascii"), hashlib.sha256).digest()

    def lookup_digest(self, key: str) -> bytes | None:
        """The stored hash to look up, or None for a key that cannot exist here (wrong shape,
        checksum or environment): refused without touching the database."""
        if not well_formed(key) or not key.startswith(f"pk_{self._mode}_"):
            return None
        return self.digest(key)

    def __repr__(self) -> str:
        return f"PublishableKeys(mode={self._mode!r})"
