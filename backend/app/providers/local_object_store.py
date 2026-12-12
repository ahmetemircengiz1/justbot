"""Object store on a dedicated local volume (v1 adapter; decision record 2026-12-10-nesne-deposu).

Layout: `<root>/<institution uuid>/<32 hex>`; nothing else is ever created
there except short-lived `.part-*` files of writes in progress (a crash can
leave one behind; `sweep_partials` removes old ones at startup).

Paths come only from validated keys (fixed alphabet, no separators beyond the
one between prefix and name), so `..`, absolute paths and drive letters cannot
occur. On top of that the adapter refuses symbolic links anywhere below the
root: the institution directory must be a real directory, files are opened
with O_NOFOLLOW where the platform has it, and the file opened must be the one
`lstat` saw (covers platforms without O_NOFOLLOW and a swap in between).

File I/O is blocking, so every call runs in a worker thread (CON-022). Those
calls are shielded from cancellation: a cancelled request stops waiting, but
the descriptor is closed only after the running call is over, so it is never
closed under a read or write, and an open that completes late is still closed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import time
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from app.providers.object_store import (
    KEY,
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

logger = logging.getLogger(__name__)

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_BINARY = getattr(os, "O_BINARY", 0)
PART_PREFIX = ".part-"


class _Handle:
    """One file descriptor driven from worker threads, safe under task cancellation."""

    def __init__(self) -> None:
        self._fd: int | None = None
        self._last: asyncio.Future[Any] | None = None
        self._opening = False

    async def _run(self, fn: Callable[..., Any], *args: Any) -> Any:
        self._last = asyncio.ensure_future(asyncio.to_thread(fn, *args))
        return await asyncio.shield(self._last)

    async def open(self, path: Path, flags: int, mode: int = 0o600) -> int:
        self._opening = True
        self._fd = await self._run(os.open, path, flags, mode)
        self._opening = False
        return self._fd

    async def call(self, fn: Callable[..., Any], *args: Any) -> Any:
        if self._fd is None:
            raise ObjectStoreError("file is not open")
        return await self._run(fn, self._fd, *args)

    async def close(self) -> None:
        last = self._last
        if last is not None:
            await asyncio.wait({last})  # never close under a running call
            if self._opening and not last.cancelled() and last.exception() is None:
                self._fd = last.result()  # an open that finished after its caller was cancelled
            self._opening = False
        if self._fd is not None:
            fd, self._fd = self._fd, None
            await asyncio.shield(asyncio.to_thread(os.close, fd))


def _is_institution_folder(name: str) -> bool:
    try:
        return str(uuid.UUID(name)) == name
    except ValueError:
        return False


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
    def _regular(path: Path) -> os.stat_result | None:
        """The lstat of a regular file there, None if nothing is there; refuses anything else."""
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise ObjectKeyError("invalid object location")
        return info

    # --- port -------------------------------------------------------------------------------

    async def put(
        self, key: str, institution_id: uuid.UUID, chunks: AsyncIterable[bytes], *, max_bytes: int
    ) -> StoredObject:
        final = await asyncio.to_thread(self._path, key, institution_id, create=True)
        if await asyncio.to_thread(self._regular, final) is not None:
            raise ObjectExists("object already stored")
        digest = Digest(max_bytes)
        part = final.with_name(f"{PART_PREFIX}{uuid.uuid4().hex}")
        handle = _Handle()
        try:
            await handle.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _BINARY)
            async for chunk in chunks:
                if not isinstance(chunk, bytes | bytearray | memoryview):
                    raise TypeError("object chunks must be bytes")
                data = bytes(chunk)
                digest.add(data)
                await handle.call(_write_all, data)
            await handle.call(os.fsync)
            await handle.close()
            try:
                # A hard link lands the file atomically and fails if the name is taken: an
                # object is never replaced, even by a concurrent writer of the same key.
                await asyncio.shield(asyncio.to_thread(os.link, part, final))
            except FileExistsError:
                raise ObjectExists("object already stored") from None
        finally:
            await handle.close()
            await asyncio.shield(asyncio.to_thread(_unlink_quietly, part))
        try:
            await asyncio.to_thread(_fsync_directory, final.parent)
        except OSError:
            # The object is stored and readable; only the durability of its name across a
            # power loss is in doubt. Failing here would orphan it behind a failed request.
            logger.warning("object_store_dir_fsync_failed store=local")
        return StoredObject(key, digest.size, digest.hexdigest)

    async def get(self, key: str, institution_id: uuid.UUID) -> AsyncIterator[bytes]:
        path = await asyncio.to_thread(self._path, key, institution_id)
        seen = await asyncio.to_thread(self._regular, path)
        if seen is None:
            raise ObjectNotFound("object not found")
        # Everything a caller must answer before sending a response is checked here; the file
        # is opened only when the stream is read, so an unread stream holds no descriptor.
        return self._read(path, seen)

    async def _read(self, path: Path, seen: os.stat_result) -> AsyncIterator[bytes]:
        handle = _Handle()
        try:
            try:
                await handle.open(path, os.O_RDONLY | _NOFOLLOW | _BINARY, 0)
            except FileNotFoundError:
                raise ObjectNotFound("object not found") from None
            except OSError as error:  # e.g. ELOOP from O_NOFOLLOW on a link
                raise ObjectKeyError("invalid object location") from error
            opened = await handle.call(os.fstat)
            if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (seen.st_dev, seen.st_ino):
                raise ObjectKeyError("invalid object location")
            while True:
                chunk = await handle.call(os.read, READ_CHUNK)
                if not chunk:
                    return
                yield chunk
        finally:
            await handle.close()

    async def delete(self, key: str, institution_id: uuid.UUID) -> bool:
        try:
            path = await asyncio.to_thread(self._path, key, institution_id)
        except ObjectNotFound:
            return False
        if await asyncio.to_thread(self._regular, path) is None:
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
        return await asyncio.to_thread(self._regular, path) is not None

    async def stale_keys(self, older_than: timedelta) -> list[tuple[uuid.UUID, str]]:
        return await asyncio.to_thread(self._stale, older_than)

    def _stale(self, older_than: timedelta) -> list[tuple[uuid.UUID, str]]:
        cutoff = time.time() - older_than.total_seconds()
        found: list[tuple[uuid.UUID, str]] = []
        with os.scandir(self._root) as institutions:
            for folder in institutions:
                if not _is_institution_folder(folder.name) or not folder.is_dir(follow_symlinks=False):
                    continue
                institution = uuid.UUID(folder.name)
                # A delete may remove a file (or an emptied folder) between listing and stat: skip it.
                try:
                    with os.scandir(folder.path) as entries:
                        for entry in entries:
                            key = f"{folder.name}/{entry.name}"
                            if not KEY.fullmatch(key) or not entry.is_file(follow_symlinks=False):
                                continue  # partial writes and anything else are not objects
                            try:
                                written = entry.stat(follow_symlinks=False).st_mtime
                            except FileNotFoundError:
                                continue
                            if written < cutoff:
                                found.append((institution, key))
                except FileNotFoundError:
                    continue
        return found

    # --- housekeeping ---------------------------------------------------------------------------

    def sweep_partials(self, older_than: timedelta) -> int:
        """Remove `.part-*` files older than `older_than`, left by a crashed write. Blocking: call
        at startup or from a worker thread. Touches only regular files in institution folders."""
        cutoff = time.time() - older_than.total_seconds()
        removed = 0
        with os.scandir(self._root) as institutions:
            for folder in institutions:
                if not _is_institution_folder(folder.name) or not folder.is_dir(follow_symlinks=False):
                    continue
                with os.scandir(folder.path) as entries:
                    for entry in entries:
                        if not entry.name.startswith(PART_PREFIX) or not entry.is_file(follow_symlinks=False):
                            continue
                        if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                            _unlink_quietly(Path(entry.path))
                            removed += 1
        return removed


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
