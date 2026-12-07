"""Opaque, signed list cursors (API-006).

A cursor carries the sort key of the last item served: a timestamp and a
UUID. It is HMAC-signed and bound to the list it came from, so a client can
neither forge a position nor replay a cursor against another list. Decoding
never raises; anything malformed, tampered or foreign is None.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

_VERSION = 1
_TAG_BYTES = 16
_PAYLOAD = struct.Struct(">Bq16s")  # version, microseconds since epoch, uuid
MAX_CURSOR_LENGTH = 128


@dataclass(frozen=True)
class Position:
    at: datetime
    id: uuid.UUID


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes | None:
    if not text or len(text) > MAX_CURSOR_LENGTH or not all(c.isalnum() or c in "-_" for c in text):
        return None
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None


class CursorCodec:
    def __init__(self, key: bytes) -> None:
        if len(key) < 32:
            raise ValueError("cursor key must be at least 32 bytes")
        self._key = key

    def _tag(self, list_name: str, payload: bytes) -> bytes:
        message = list_name.encode("utf-8") + b"\x00" + payload
        return hmac.new(self._key, message, hashlib.sha256).digest()[:_TAG_BYTES]

    def encode(self, list_name: str, position: Position) -> str:
        micros = int(position.at.timestamp() * 1_000_000)
        payload = _PAYLOAD.pack(_VERSION, micros, position.id.bytes)
        return _b64(payload + self._tag(list_name, payload))

    def decode(self, list_name: str, cursor: str | None) -> Position | None:
        raw = _unb64(cursor) if isinstance(cursor, str) else None
        if raw is None or len(raw) != _PAYLOAD.size + _TAG_BYTES:
            return None
        payload, tag = raw[: _PAYLOAD.size], raw[_PAYLOAD.size :]
        if not hmac.compare_digest(tag, self._tag(list_name, payload)):
            return None
        version, micros, id_bytes = _PAYLOAD.unpack(payload)
        if version != _VERSION:
            return None
        try:
            at = datetime.fromtimestamp(micros / 1_000_000, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
        return Position(at, uuid.UUID(bytes=id_bytes))
