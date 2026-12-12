# covers: SEC-070, OPS-050, ARC-001
"""Object store port: the local volume adapter and the fake share one contract."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
import uuid
from datetime import timedelta
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.providers.fakes import FakeObjectStore
from app.providers.local_object_store import LocalObjectStore
from app.providers.object_store import (
    ObjectExists,
    ObjectKeyError,
    ObjectNotFound,
    ObjectStore,
    ObjectTooLarge,
    check_key,
    new_key,
)

A = uuid.UUID("0193a8a0-0000-7000-8000-00000000000a")
B = uuid.UUID("0193a8a0-0000-7000-8000-00000000000b")
MB = 1024 * 1024


async def stream(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def read(store: ObjectStore, key: str, institution: uuid.UUID) -> bytes:
    return b"".join([chunk async for chunk in await store.get(key, institution)])


def leftovers(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and p.name.startswith(".part-"))


@pytest.fixture(params=["local", "fake"])
def store(request, tmp_path) -> ObjectStore:
    return LocalObjectStore(tmp_path) if request.param == "local" else FakeObjectStore()


# --- the contract ---------------------------------------------------------------------------------------


async def test_round_trip_records_size_and_sha256(store) -> None:
    key = new_key(A)
    data = os.urandom(200_000)
    stored = await store.put(key, A, stream(data[:70_000], data[70_000:]), max_bytes=MB)
    assert (stored.key, stored.size, stored.sha256) == (key, len(data), hashlib.sha256(data).hexdigest())
    assert await read(store, key, A) == data
    assert await store.exists(key, A)
    assert await store.delete(key, A) is True
    assert await store.delete(key, A) is False
    assert not await store.exists(key, A)
    with pytest.raises(ObjectNotFound):
        await read(store, key, A)


async def test_the_cap_holds_while_streaming_and_nothing_is_kept(store, tmp_path) -> None:
    key = new_key(A)
    with pytest.raises(ObjectTooLarge):
        await store.put(key, A, stream(b"x" * 600, b"y" * 600), max_bytes=1000)
    assert not await store.exists(key, A)
    assert leftovers(tmp_path) == []
    # Exactly at the cap is fine; an empty object is fine.
    assert (await store.put(key, A, stream(b"x" * 1000), max_bytes=1000)).size == 1000
    assert (await store.put(new_key(A), A, stream(), max_bytes=1000)).size == 0


async def test_an_object_is_never_replaced(store) -> None:
    key = new_key(A)
    await store.put(key, A, stream(b"first"), max_bytes=MB)
    with pytest.raises(ObjectExists):
        await store.put(key, A, stream(b"second"), max_bytes=MB)
    assert await read(store, key, A) == b"first"


async def test_concurrent_writers_of_one_key_leave_exactly_one_object(store, tmp_path) -> None:
    key = new_key(A)
    results = await asyncio.gather(
        *(store.put(key, A, stream(bytes([n]) * 5000), max_bytes=MB) for n in range(5)), return_exceptions=True
    )
    winners = [r for r in results if not isinstance(r, BaseException)]
    assert len(winners) == 1
    assert all(isinstance(r, ObjectExists) for r in results if isinstance(r, BaseException))
    assert hashlib.sha256(await read(store, key, A)).hexdigest() == winners[0].sha256
    assert leftovers(tmp_path) == []


async def test_a_failing_stream_stores_nothing(store, tmp_path) -> None:
    async def broken() -> AsyncIterator[bytes]:
        yield b"partial"
        raise RuntimeError("client went away")

    key = new_key(A)
    with pytest.raises(RuntimeError):
        await store.put(key, A, broken(), max_bytes=MB)
    with pytest.raises(TypeError):
        await store.put(key, A, stream("text"), max_bytes=MB)  # type: ignore[arg-type]
    assert not await store.exists(key, A)
    assert leftovers(tmp_path) == []


async def test_another_institution_can_neither_write_nor_read_nor_delete(store) -> None:
    key = new_key(A)
    await store.put(key, A, stream(b"secret of A"), max_bytes=MB)
    with pytest.raises(ObjectKeyError):
        await store.put(new_key(A), B, stream(b"x"), max_bytes=MB)
    with pytest.raises(ObjectKeyError):
        await read(store, key, B)
    with pytest.raises(ObjectKeyError):
        await store.exists(key, B)
    with pytest.raises(ObjectKeyError):
        await store.delete(key, B)
    assert await read(store, key, A) == b"secret of A"


@pytest.mark.parametrize(
    "key",
    [
        "",
        "../" + "0" * 32,
        f"{A}/../{B}/" + "0" * 32,
        f"{A}/" + "../" * 3 + "etc/passwd",
        "/etc/passwd",
        f"/{A}/" + "0" * 32,
        "C:" + chr(92) + "Windows" + chr(92) + "win.ini",
        f"{A}" + chr(92) + "0" * 32,
        f"{A}/" + "0" * 31,
        f"{A}/" + "0" * 33,
        f"{A}/" + "G" * 32,
        f"{A}/" + "A" * 32,  # upper case hex is not ours
        f"{str(A).upper()}/" + "0" * 32,
        f"{A}/" + "0" * 32 + "/x",
        f"{A}//" + "0" * 32,
        f"{A}/" + "0" * 31 + chr(0),
        f"{A}/" + "0" * 32 + chr(10),
        f"{A}/.part-" + "0" * 26,
    ],
)
async def test_malformed_keys_never_reach_the_store(store, key, tmp_path) -> None:
    with pytest.raises(ObjectKeyError):
        await store.put(key, A, stream(b"x"), max_bytes=MB)
    with pytest.raises(ObjectKeyError):
        await read(store, key, A)
    with pytest.raises(ObjectKeyError):
        await store.exists(key, A)
    with pytest.raises(ObjectKeyError):
        await store.delete(key, A)
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


async def test_errors_come_before_the_stream_is_read(store) -> None:
    # A download endpoint awaits get() before sending headers, so it can still answer 404.
    key = new_key(A)
    with pytest.raises(ObjectNotFound):
        await store.get(key, A)  # nothing stored for A yet
    await store.put(new_key(A), A, stream(b"other"), max_bytes=MB)
    with pytest.raises(ObjectNotFound):
        await store.get(key, A)  # A has objects, just not this one
    await store.put(key, A, stream(b"x"), max_bytes=MB)
    with pytest.raises(ObjectKeyError):
        await store.get(key, B)
    with pytest.raises(ObjectKeyError):
        await store.get("../" + key, A)


async def test_only_bytes_are_accepted_as_chunks(store) -> None:
    key = new_key(A)
    with pytest.raises(TypeError):
        await store.put(key, A, stream(b"ok", 3), max_bytes=MB)  # type: ignore[arg-type]
    assert not await store.exists(key, A)


def test_keys_are_random_and_carry_the_institution_prefix() -> None:
    keys = {new_key(A) for _ in range(100)}
    assert len(keys) == 100
    assert all(check_key(k, A)[0] == str(A) for k in keys)
    with pytest.raises(TypeError):
        new_key(str(A))  # type: ignore[arg-type]


# --- local adapter: links and the root -------------------------------------------------------------------


def symlink_or_skip(target: Path, link: Path, *, directory: bool = False) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("creating symbolic links needs privileges on this machine (CI runs Linux)")


async def test_a_linked_institution_directory_is_refused(tmp_path) -> None:
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    root.mkdir(), elsewhere.mkdir()
    symlink_or_skip(elsewhere, root / str(A), directory=True)
    store = LocalObjectStore(root)
    with pytest.raises(ObjectKeyError):
        await store.put(new_key(A), A, stream(b"x"), max_bytes=MB)
    assert list(elsewhere.iterdir()) == []


async def test_a_linked_object_is_never_followed(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    store = LocalObjectStore(root)
    key = new_key(A)
    await store.put(new_key(A), A, stream(b"seed"), max_bytes=MB)  # creates the institution directory
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"not an object")
    symlink_or_skip(outside, root / key)
    with pytest.raises(ObjectKeyError):
        await read(store, key, A)
    with pytest.raises(ObjectKeyError):
        await store.exists(key, A)
    with pytest.raises(ObjectKeyError):
        await store.delete(key, A)
    with pytest.raises((ObjectKeyError, ObjectExists)):
        await store.put(key, A, stream(b"overwrite"), max_bytes=MB)
    assert outside.read_bytes() == b"not an object"


def test_the_root_must_be_a_real_directory(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        LocalObjectStore(tmp_path / "missing")
    file_root = tmp_path / "file"
    file_root.write_bytes(b"")
    with pytest.raises(ValueError):
        LocalObjectStore(file_root)
    real = tmp_path / "real"
    real.mkdir()
    symlink_or_skip(real, tmp_path / "link", directory=True)
    with pytest.raises(ValueError):
        LocalObjectStore(tmp_path / "link")


async def test_objects_are_private_to_the_runtime_user(tmp_path) -> None:
    if os.name != "posix":
        pytest.skip("POSIX permission bits")
    store = LocalObjectStore(tmp_path)
    key = new_key(A)
    await store.put(key, A, stream(b"x"), max_bytes=MB)
    assert (tmp_path / key).stat().st_mode & 0o777 == 0o600
    assert (tmp_path / str(A)).stat().st_mode & 0o777 == 0o700


# --- configuration ----------------------------------------------------------------------------------------


def test_builder_picks_the_adapter_from_settings(tmp_path, strong_secrets) -> None:
    from app.config import Environment, Settings
    from app.providers import build_object_store

    base = strong_secrets
    local = Settings(justbot_env=Environment.TEST, object_store_root=str(tmp_path), **base)
    assert isinstance(build_object_store(local), LocalObjectStore)
    assert isinstance(build_object_store(Settings(justbot_env=Environment.TEST, **base)), FakeObjectStore)
    with pytest.raises(ValueError, match="absolute"):
        Settings(justbot_env=Environment.TEST, object_store_root="relative/dir", **base)


def test_an_unusable_root_stops_startup_without_naming_the_path(tmp_path, strong_secrets) -> None:
    from app.config import Environment, Settings
    from app.providers import build_object_store

    missing = tmp_path / "not-created"
    with pytest.raises(RuntimeError) as caught:
        build_object_store(Settings(justbot_env=Environment.TEST, object_store_root=str(missing), **strong_secrets))
    assert str(missing) not in str(caught.value) and "not-created" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_the_image_creates_the_object_folder_in_one_shell_command() -> None:
    # A literal backslash-n instead of a line continuation once made the shell create a stray,
    # runtime-writable folder next to the code.
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")
    assert chr(92) + "n " not in dockerfile and chr(92) + "n\t" not in dockerfile
    lines = [line.rstrip() for line in dockerfile.splitlines()]
    start = next(i for i, line in enumerate(lines) if line.startswith("RUN mkdir -p /var/lib/justbot/objects"))
    command = []
    for line in lines[start:]:
        command.append(line.removesuffix(chr(92)).strip())
        if not line.endswith(chr(92)):
            break
    assert " ".join(command).removeprefix("RUN ").split(" && ") == [
        "mkdir -p /var/lib/justbot/objects",
        "chown 10001:10001 /var/lib/justbot/objects",
        "chmod 700 /var/lib/justbot/objects",
    ]


# --- local adapter: cancellation, durability, housekeeping -----------------------------------------------


class FdLedger:
    """Wraps os.open/os.close to see which descriptors the adapter opened and closed."""

    def __init__(self, monkeypatch, *, open_delay: float = 0.0) -> None:
        self.opened: list[int] = []
        self.closed: list[int] = []
        real_open, real_close = os.open, os.close

        def slow_open(*args, **kwargs):
            time.sleep(open_delay)
            fd = real_open(*args, **kwargs)
            self.opened.append(fd)
            return fd

        def tracked_close(fd):
            self.closed.append(fd)
            real_close(fd)

        monkeypatch.setattr(os, "open", slow_open)
        monkeypatch.setattr(os, "close", tracked_close)

    def leaked(self) -> set[int]:
        return set(self.opened) - set(self.closed)


async def test_cancelling_a_write_during_open_leaks_nothing(tmp_path, monkeypatch) -> None:
    store = LocalObjectStore(tmp_path)
    ledger = FdLedger(monkeypatch, open_delay=0.3)
    key = new_key(A)
    task = asyncio.create_task(store.put(key, A, stream(b"x" * 100), max_bytes=MB))
    await asyncio.sleep(0.1)  # the open is now running in its thread
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ledger.opened and ledger.leaked() == set()
    assert leftovers(tmp_path) == [] and not await store.exists(key, A)


async def test_cancelling_a_write_mid_stream_leaks_nothing(tmp_path, monkeypatch) -> None:
    store = LocalObjectStore(tmp_path)
    ledger = FdLedger(monkeypatch)
    started = asyncio.Event()

    async def stalled() -> AsyncIterator[bytes]:
        yield b"first"
        started.set()
        await asyncio.sleep(3600)
        yield b"never"

    key = new_key(A)
    task = asyncio.create_task(store.put(key, A, stalled(), max_bytes=MB))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ledger.opened and ledger.leaked() == set()
    assert leftovers(tmp_path) == [] and not await store.exists(key, A)


async def test_a_stream_left_unread_or_abandoned_holds_no_descriptor(tmp_path, monkeypatch) -> None:
    store = LocalObjectStore(tmp_path)
    key = new_key(A)
    await store.put(key, A, stream(os.urandom(300_000)), max_bytes=MB)
    ledger = FdLedger(monkeypatch)
    body = await store.get(key, A)
    assert ledger.opened == []  # nothing is opened until the stream is read
    first = await anext(body)
    assert len(first) > 0 and len(ledger.opened) == 1
    await body.aclose()  # the client went away after the first chunk
    assert ledger.leaked() == set()


async def test_a_failed_folder_sync_does_not_orphan_a_stored_object(tmp_path, monkeypatch) -> None:
    import app.providers.local_object_store as local

    def failing(directory) -> None:
        raise OSError("EIO")

    monkeypatch.setattr(local, "_fsync_directory", failing)
    store = LocalObjectStore(tmp_path)
    key = new_key(A)
    stored = await store.put(key, A, stream(b"kept"), max_bytes=MB)
    assert stored.size == 4 and await read(store, key, A) == b"kept"


def test_the_sweep_removes_only_old_partial_writes(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)
    folder = tmp_path / str(A)
    folder.mkdir()
    old_part, new_part, kept_object = folder / ".part-old", folder / ".part-new", folder / ("0" * 32)
    for path in (old_part, new_part, kept_object):
        path.write_bytes(b"x")
    stranger = tmp_path / "not-an-institution"
    stranger.mkdir()
    (stranger / ".part-old").write_bytes(b"x")
    two_hours_ago = time.time() - 7200
    for path in (old_part, kept_object, stranger / ".part-old"):
        os.utime(path, (two_hours_ago, two_hours_ago))
    assert store.sweep_partials(timedelta(hours=1)) == 1
    assert not old_part.exists()
    assert new_part.exists() and kept_object.exists() and (stranger / ".part-old").exists()


# --- stale keys (the orphan sweep) ------------------------------------------------------------------------


async def test_stale_keys_lists_old_objects_of_every_institution_only(store, tmp_path) -> None:
    old_a, old_b, fresh = new_key(A), new_key(B), new_key(A)
    for key, owner in ((old_a, A), (old_b, B), (fresh, A)):
        await store.put(key, owner, stream(b"x"), max_bytes=MB)
    hours_ago = time.time() - 7 * 3600
    if isinstance(store, LocalObjectStore):
        for key in (old_a, old_b):
            os.utime(tmp_path / key, (hours_ago, hours_ago))
        (tmp_path / str(A) / ".part-old").write_bytes(b"p")
        os.utime(tmp_path / str(A) / ".part-old", (hours_ago, hours_ago))
        (tmp_path / "not-an-institution").mkdir()
    else:
        for key in (old_a, old_b):
            store.written_at[key] = hours_ago
    assert sorted(await store.stale_keys(timedelta(hours=6))) == sorted([(A, old_a), (B, old_b)])


async def test_stale_keys_skips_files_and_folders_removed_while_listing(tmp_path, monkeypatch) -> None:
    store = LocalObjectStore(tmp_path)
    gone, kept, emptied = new_key(A), new_key(A), new_key(B)
    for key, owner in ((gone, A), (kept, A), (emptied, B)):
        await store.put(key, owner, stream(b"x"), max_bytes=MB)
        os.utime(tmp_path / key, (time.time() - 7 * 3600,) * 2)
    real_scandir = os.scandir

    class Vanished:
        """A listed entry whose file is deleted before its stat (POSIX DirEntry stats lazily)."""

        def __init__(self, entry):
            self.name, self.path, self._entry = entry.name, entry.path, entry

        def is_file(self, *, follow_symlinks=True):
            return self._entry.is_file(follow_symlinks=follow_symlinks)

        def stat(self, *, follow_symlinks=True):
            raise FileNotFoundError(self.path)

    def racing(path):
        # A concurrent delete: `gone` vanishes after it was listed; B's folder vanishes before it is opened.
        if Path(path) == tmp_path / str(B):
            raise FileNotFoundError(path)
        listing = list(real_scandir(path))
        if Path(path) == tmp_path / str(A):
            listing = [Vanished(entry) if entry.name == Path(gone).name else entry for entry in listing]

        class Listing:
            def __enter__(self):
                return iter(listing)

            def __exit__(self, *_exc):
                return False

        return Listing()

    monkeypatch.setattr("app.providers.local_object_store.os.scandir", racing)
    assert await store.stale_keys(timedelta(hours=6)) == [(A, kept)]
