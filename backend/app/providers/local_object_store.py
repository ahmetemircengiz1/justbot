"""Object store on a dedicated local volume (v1 adapter; decision record 2026-12-10-nesne-deposu).

Layout: `<root>/<institution uuid>/<32 hex>`; nothing else is ever created
there except short-lived `.part-*` files of writes in progress.

Paths come only from validated keys (fixed alphabet, no separators beyond the
one between prefix and name), so `..`, absolute paths and drive letters cannot
occur. On top of that the adapter refuses symbolic links anywhere below the
root: the institution directory must be a real directory and files are opened
with O_NOFOLLOW where the platform has it, then checked to be regular files.

File I/O is blocking, so every call runs in a worker thread (CON-022).
"""

from __future__ import annotations

import asyncio
import os
import stat
import uuid
from collections.abc import AsyncIterable, AsyncIterator
from pathlib import Path

from app.providers.object_store import (
    READ_CHUNK,
    Digest,
    ObjectExists,
    ObjectKeyError,
    ObjectNotFound,
    ObjectStore,
    ObjectStoreError,
    StoredObject,
    check_key,
)

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_BINARY = getattr(os, "O_BINARY", 0)


class LocalObjectStore(ObjectStore):
    name = "local"

    def __init__(self, root: str | Path) -> None:
        path = Path(root)
        info = os.lstat(path)  # raises if missing
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("object store root must be a real directory")
        self._root = path.resolve(strict=True)

    # --- paths ------------------------------------------------------------------------------

    def _directory(self, institution: str, *, create: bool) -> Path:
        directory = self._root / institution
        try:
            info = os.lstat(directory)
        except FileNotFoundError:
            if not create:
                raise ObjectNotFound("object not found") from None
            try:
                os.mkdir(directory, 0o700)
            except FileExistsError:
                pass
            info = os.lstat(directory)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ObjectKeyError("invalid object location")
        return directory

    def _path(self, key: str, institution_id: uuid.UUID, *, create: bool = False) -> Path:
        institution, name = check_key(key, institution_id)
        return self._directory(institution, create=create) / name

    @staticmethod
    def _regular(path: Path) -> bool:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(info.st_mode):
            raise ObjectKeyError("invalid object location")
        return True

    # --- port -------------------------------------------------------------------------------

    async def put(
        self, key: str, institution_id: uuid.UUID, chunks: AsyncIterable[bytes], *, max_bytes: int
    ) -> StoredObject:
        final = await asyncio.to_thread(self._path, key, institution_id, create=True)
        if await asyncio.to_thread(self._regular, final):
            raise ObjectExists("object already stored")
        digest = Digest(max_bytes)
        part = final.with_name(f".part-{uuid.uuid4().hex}")
        fd = await asyncio.to_thread(
            os.open, part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _BINARY, 0o600
        )
        try:
            try:
                async for chunk in chunks:
                    if not isinstance(chunk, bytes | bytearray | memoryview):
                        raise TypeError("object chunks must be bytes")
                    data = bytes(chunk)
                    digest.add(data)
                    await asyncio.to_thread(_write_all, fd, data)
                await asyncio.to_thread(os.fsync, fd)
            finally:
                await asyncio.to_thread(os.close, fd)
            try:
                # A hard link lands the file atomically and fails if the name is taken: an
                # object is never replaced, even by a concurrent writer of the same key.
                await asyncio.to_thread(os.link, part, final)
            except FileExistsError:
                raise ObjectExists("object already stored") from None
            await asyncio.to_thread(_fsync_directory, final.parent)
        finally:
            await asyncio.to_thread(_unlink_quietly, part)
        return StoredObject(key, digest.size, digest.hexdigest)

    async def get(self, key: str, institution_id: uuid.UUID) -> AsyncIterator[bytes]:
        path = await asyncio.to_thread(self._path, key, institution_id)
        # The name must be a regular file (not a link), and the file opened must be that
        # very file: O_NOFOLLOW where the platform has it, plus an identity check that also
        # covers platforms without it and a swap between the check and the open.
        if not await asyncio.to_thread(self._regular, path):
            raise ObjectNotFound("object not found")
        before = await asyncio.to_thread(os.lstat, path)
        try:
            fd = await asyncio.to_thread(os.open, path, os.O_RDONLY | _NOFOLLOW | _BINARY)
        except FileNotFoundError:
            raise ObjectNotFound("object not found") from None
        except OSError as error:  # e.g. ELOOP from O_NOFOLLOW on a link
            raise ObjectKeyError("invalid object location") from error
        try:
            opened = await asyncio.to_thread(os.fstat, fd)
            if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise ObjectKeyError("invalid object location")
            while True:
                chunk = await asyncio.to_thread(os.read, fd, READ_CHUNK)
                if not chunk:
                    return
                yield chunk
        finally:
            await asyncio.to_thread(os.close, fd)

    async def delete(self, key: str, institution_id: uuid.UUID) -> bool:
        try:
            path = await asyncio.to_thread(self._path, key, institution_id)
        except ObjectNotFound:
            return False
        if not await asyncio.to_thread(self._regular, path):
            return False
        try:
            await asyncio.to_thread(os.unlink, path)
        except FileNotFoundError:
            return False
        return True

    async def exists(self, key: str, institution_id: uuid.UUID) -> bool:
        try:
            path = await asyncio.to_thread(self._path, key, institution_id)
        except ObjectNotFound:
            return False
        return await asyncio.to_thread(self._regular, path)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise ObjectStoreError("short write")
        view = view[written:]


def _fsync_directory(directory: Path) -> None:
    """Make the new name durable (POSIX); directories cannot be opened this way on Windows."""
    if os.name != "posix":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _unlink_quietly(path: Path) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
