"""Identifier helpers (Spec 01 §5).

Primary keys are UUIDv7 (time-ordered, index friendly). Identifiers shown
outside the system are a type prefix plus random base62 text, so internal
keys and creation order never leak.
"""

from __future__ import annotations

import os
import secrets
import time
import uuid

_BASE62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
PUBLIC_ID_PREFIXES = frozenset({"inst", "bot", "wdg", "src", "doc", "cnv", "msg", "job", "col", "usr", "inv", "ses", "sag", "gap", "gate", "key", "dom", "crw", "cfl"})
PUBLIC_ID_RANDOM_CHARS = 22  # about 131 bits

PLATFORM_INSTITUTION_ID = uuid.UUID("00000000-0000-7000-8000-000000000001")


def uuid7() -> uuid.UUID:
    """RFC 9562 UUIDv7: 48-bit Unix milliseconds, version, 74 random bits."""
    millis = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")
    value = (millis & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76
    value |= ((rand >> 62) & 0xFFF) << 64
    value |= 0b10 << 62
    value |= rand & ((1 << 62) - 1)
    return uuid.UUID(int=value)


def public_id(prefix: str) -> str:
    if prefix not in PUBLIC_ID_PREFIXES:
        raise ValueError(f"unknown public id prefix {prefix!r}")
    body = "".join(secrets.choice(_BASE62) for _ in range(PUBLIC_ID_RANDOM_CHARS))
    return f"{prefix}_{body}"


def is_public_id(value: str, prefix: str) -> bool:
    head, sep, body = value.partition("_")
    return (
        sep == "_"
        and head == prefix
        and len(body) == PUBLIC_ID_RANDOM_CHARS
        and all(c in _BASE62 for c in body)
    )
