"""Object store port: uploaded files (SEC-070, OPS-050; decision record 2026-12-10-nesne-deposu).

Keys are made here, never taken from a user: `<institution uuid>/<32 hex>`.
The user's file name is display metadata in the database and never part of a
path. Every operation names the institution it acts for, and a key under any
other institution's prefix is refused before the store is touched.

Writes stream with a byte cap enforced while reading, record size and SHA-256,
land atomically and never replace an existing object.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import timedelta
from abc import ABC, abstractmethod
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass

KEY = re.compile(r"(?P<institution>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/(?P<name>[0-9a-f]{32})")
READ_CHUNK = 64 * 1024


class ObjectStoreError(Exception):
    """Base class; messages hold no paths or file names (ING-120)."""


class ObjectKeyError(ObjectStoreError):
    """The key is malformed or belongs to another institution."""


class ObjectTooLarge(ObjectStoreError):
    """The stream went past the byte cap; nothing was stored."""


class ObjectExists(ObjectStoreError):
    """An object with that key is already stored; objects are never replaced."""


class ObjectNotFound(ObjectStoreError):
    pass


@dataclass(frozen=True)
class StoredObject:
    key: str
    size: int
    sha256: str


def new_key(institution_id: uuid.UUID) -> str:
    """A fresh random key under the institution's prefix."""
    if not isinstance(institution_id, uuid.UUID):
        raise TypeError("institution_id must be a UUID")
    return f"{institution_id}/{uuid.uuid4().hex}"


def check_key(key: str, institution_id: uuid.UUID) -> tuple[str, str]:
    """(institution part, name part) of a well-formed key of this institution; ObjectKeyError otherwise."""
    if not isinstance(key, str) or not isinstance(institution_id, uuid.UUID):
        raise ObjectKeyError("invalid object key")
    match = KEY.fullmatch(key)
    if match is None or match["institution"] != str(institution_id):
        raise ObjectKeyError("invalid object key")
    return match["institution"], match["name"]


class Digest:
    """Running size and SHA-256 with the byte cap; raises as soon as the cap is passed."""

    def __init__(self, max_bytes: int) -> None:
        if max_bytes < 0:
            raise ValueError("max_bytes must not be negative")
        self.max_bytes = max_bytes
        self.size = 0
        self._sha = hashlib.sha256()

    def add(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > self.max_bytes:
            raise ObjectTooLarge("object exceeds the size limit")
        self._sha.update(chunk)

    @property
    def hexdigest(self) -> str:
        return self._sha.hexdigest()


class ObjectStore(ABC):
    name: str

    @abstractmethod
    async def put(
        self, key: str, institution_id: uuid.UUID, chunks: AsyncIterable[bytes], *, max_bytes: int
    ) -> StoredObject:
        """Store the stream under `key`; ObjectTooLarge past `max_bytes`, ObjectExists if taken."""

    @abstractmethod
    async def get(self, key: str, institution_id: uuid.UUID) -> AsyncIterator[bytes]:
        """The object's content as a stream. Every error a caller must answer before sending a
        response (malformed or foreign key, missing object, link) is raised by this await, not
        by the stream, so a download endpoint can still answer 404."""

    @abstractmethod
    async def delete(self, key: str, institution_id: uuid.UUID) -> bool:
        """True if an object was removed, False if there was none."""

    @abstractmethod
    async def exists(self, key: str, institution_id: uuid.UUID) -> bool: ...

    @abstractmethod
    async def stale_keys(self, older_than: timedelta) -> list[tuple[uuid.UUID, str]]:
        """(institution, key) of every stored object last written more than `older_than` ago:
        the candidates of the orphan sweep, which keeps those a document version still names."""
