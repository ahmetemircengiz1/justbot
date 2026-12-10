# covers: SEC-070, OPS-050, ARC-001
"""Object store port: the local volume adapter and the fake share one contract."""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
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
    return b"".join([chunk async for chunk in store.get(key, institution)])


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
