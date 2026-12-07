"""Password hashing and policy (SEC-042).

- Argon2id via argon2-cffi; parameters from Settings (measured, docs/perf).
- Policy for new passwords: at least 12 characters, at most 128 bytes of UTF-8
  (longer input is refused, never silently truncated), not in the local
  breached list (NCSC top 100k, stored as digests; case-insensitive).
- Passwords are NFKC-normalized before hashing and checking (NIST SP 800-63B
  5.1.1.2), so the same password typed on different keyboards verifies.
- Hashing is CPU and memory heavy: it runs on a dedicated thread pool sized to
  the concurrency cap, so a login burst (or a flood of cancelled requests)
  cannot exhaust memory or starve the event loop.
- `verify` never raises for wrong or malformed input; it returns False.
  `dummy_verify` spends the same work for unknown accounts (timing parity).
"""

from __future__ import annotations

import asyncio
import hashlib
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import TypeVar

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.config import Settings

MIN_CHARACTERS = 12
MAX_BYTES = 128
BREACHED_LIST_PATH = Path(__file__).with_name("data") / "breached_top100k.bin"
BREACHED_DIGEST_BYTES = 16
T = TypeVar("T")


class PolicyViolation(StrEnum):
    TOO_SHORT = "password_too_short"
    TOO_LONG = "password_too_long"
    BREACHED = "password_breached"
    INVALID = "password_invalid"


class PasswordPolicyError(ValueError):
    def __init__(self, violation: PolicyViolation) -> None:
        super().__init__(violation.value)
        self.violation = violation


def normalize(password: str) -> str:
    return unicodedata.normalize("NFKC", password)


def normalize_for_breach_check(password: str) -> str:
    """Must equal the normalization in scripts/build_breached_list.py."""
    return normalize(password).casefold()


def _breach_digest(password: str) -> bytes:
    return hashlib.sha256(normalize_for_breach_check(password).encode("utf-8")).digest()[:BREACHED_DIGEST_BYTES]


@cache
def _breached_digests() -> frozenset[bytes]:
    data = BREACHED_LIST_PATH.read_bytes()
    if not data or len(data) % BREACHED_DIGEST_BYTES:
        raise RuntimeError("breached password list is missing or corrupt")
    return frozenset(data[i : i + BREACHED_DIGEST_BYTES] for i in range(0, len(data), BREACHED_DIGEST_BYTES))


def is_breached(password: str) -> bool:
    return _breach_digest(password) in _breached_digests()


def _encodable(password: str) -> bool:
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:  # lone surrogates
        return False
    return True


def _acceptable_input(password: str) -> bool:
    return _encodable(password) and _within_byte_limit(password)


def _within_byte_limit(password: str) -> bool:
    # Both the input and its normalized form: NFKC can expand some characters.
    return len(password.encode("utf-8", "surrogatepass")) <= MAX_BYTES and (
        len(normalize(password).encode("utf-8", "surrogatepass")) <= MAX_BYTES
    )


def check_policy(password: str) -> None:
    """Raise PasswordPolicyError for a new password that breaks SEC-042."""
    if not _encodable(password):
        raise PasswordPolicyError(PolicyViolation.INVALID)
    if not _within_byte_limit(password):
        raise PasswordPolicyError(PolicyViolation.TOO_LONG)
    if len(normalize(password)) < MIN_CHARACTERS:
        raise PasswordPolicyError(PolicyViolation.TOO_SHORT)
    if is_breached(password):
        raise PasswordPolicyError(PolicyViolation.BREACHED)


class PasswordService:
    """Create once at startup (`from_settings` prepares everything up front) and
    call `close()` on shutdown.

    Hashing runs on a dedicated thread pool whose size is the concurrency cap.
    A semaphore would not do: a cancelled request (client disconnect) releases
    it while its thread keeps hashing, so a disconnect flood could run more
    than the cap and exceed the memory budget. The pool bounds the running
    threads no matter what happens to the awaiting coroutines, and it is not
    bound to an event loop.
    """

    def __init__(self, hasher: PasswordHasher, max_concurrency: int) -> None:
        self.hasher = hasher
        self.executor = ThreadPoolExecutor(max_workers=max_concurrency, thread_name_prefix="argon2")
        # Startup work, so no request pays for it (first-call timing must not differ):
        self._dummy_hash = hasher.hash("dummy-password-for-timing")
        _breached_digests()

    @classmethod
    def from_settings(cls, settings: Settings) -> PasswordService:
        hasher = PasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_kib,
            parallelism=settings.argon2_parallelism,
            hash_len=32,
            salt_len=16,
            type=Type.ID,
        )
        return cls(hasher, settings.argon2_max_concurrency)

    def close(self) -> None:
        self.executor.shutdown(wait=True, cancel_futures=True)

    async def _run(self, func: Callable[..., T], *args: object) -> T:
        return await asyncio.get_running_loop().run_in_executor(self.executor, func, *args)

    async def hash(self, password: str) -> str:
        """Hash a new password after the policy check; raises PasswordPolicyError."""
        check_policy(password)
        return await self._run(self.hasher.hash, normalize(password))

    async def verify(self, stored_hash: str, password: str) -> bool:
        if not _acceptable_input(password):
            return False  # refused before any hashing work: oversized input is a cheap DoS lever
        return await self._run(self._verify_sync, stored_hash, normalize(password))

    def _verify_sync(self, stored_hash: str, normalized: str) -> bool:
        try:
            return self.hasher.verify(stored_hash, normalized)
        except (VerifyMismatchError, VerificationError, InvalidHashError, UnicodeError, ValueError):
            # Wrong password, or a stored value that is not a valid ASCII Argon2 hash.
            return False

    def needs_rehash(self, stored_hash: str) -> bool:
        try:
            return self.hasher.check_needs_rehash(stored_hash)
        except (InvalidHashError, UnicodeError, ValueError):
            return True

    async def dummy_verify(self, password: str) -> None:
        """For unknown accounts: exactly the work `verify` would do for this input
        (including the early refusal), so timing does not reveal whether the account exists."""
        await self.verify(self._dummy_hash, password)
