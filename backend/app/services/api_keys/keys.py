"""The secret key's format (SEC-090): `sk_live_` or `sk_test_`, 32 random base62 characters and
their 4-character checksum. Stored as HMAC-SHA256 under a key of its own derived from KEY_PEPPER,
so a stored `pk_` hash and a stored `sk_` hash never meet."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from app.config import Environment, Settings
from app.security.keys import derive_key, resolve_secret
from app.services.widgets.keys import ALPHABET, CHECK_LEN, PREFIX_LEN, _checksum

SECRET_KEY_PURPOSE = "justbot/secret-key/v1"
BODY_LEN = 32
KEY_LENGTH = len("sk_live_") + BODY_LEN + CHECK_LEN
_SHAPE = re.compile(r"sk_(live|test)_([0-9A-Za-z]{%d})([0-9A-Za-z]{%d})" % (BODY_LEN, CHECK_LEN))


def well_formed(key: str) -> bool:
    if len(key) != KEY_LENGTH:
        return False
    match = _SHAPE.fullmatch(key)
    return match is not None and hmac.compare_digest(_checksum(match.group(2)), match.group(3))


class SecretKeys:
    def __init__(self, hmac_key: bytes, *, live: bool) -> None:
        self._key = hmac_key
        self._mode = "live" if live else "test"

    @classmethod
    def from_settings(cls, settings: Settings) -> SecretKeys:
        pepper = resolve_secret(settings, "key_pepper")
        return cls(derive_key(pepper, SECRET_KEY_PURPOSE), live=settings.justbot_env == Environment.PROD)

    def new(self) -> tuple[str, str, bytes]:
        """A fresh key: (plain key, display prefix, stored hash). The plain key is shown once."""
        body = "".join(secrets.choice(ALPHABET) for _ in range(BODY_LEN))
        key = f"sk_{self._mode}_{body}{_checksum(body)}"
        return key, key[:PREFIX_LEN], self.digest(key)

    def digest(self, key: str) -> bytes:
        return hmac.new(self._key, key.encode("ascii"), hashlib.sha256).digest()

    def lookup_digest(self, key: str) -> bytes | None:
        """The stored hash to look up, or None for a key that cannot exist here: refused without
        touching the database."""
        if not well_formed(key) or not key.startswith(f"sk_{self._mode}_"):
            return None
        return self.digest(key)

    def __repr__(self) -> str:
        return f"SecretKeys(mode={self._mode!r})"
