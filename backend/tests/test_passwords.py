# covers: SEC-042
"""Password policy and Argon2id service."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import secrets
import unicodedata
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from app.config import Environment, Settings
from app.services.auth.passwords import (
    BREACHED_DIGEST_BYTES,
    BREACHED_LIST_PATH,
    MAX_BYTES,
    PasswordPolicyError,
    PasswordService,
    PolicyViolation,
    check_policy,
    is_breached,
    normalize_for_breach_check,
)

REPO = Path(__file__).resolve().parents[2]
BREACHED_LIST_SHA256 = "d1617e8331994c96db3052b1a8ce0f3c63ff06154e5a73e8a90100fb09a2a13b"
LONE_SURROGATE = chr(0xD800)


def fast_settings(**overrides: int) -> Settings:
    """Lowest allowed cost: tests exercise behaviour, not strength."""
    values = {"argon2_time_cost": 2, "argon2_memory_kib": 19_456, "argon2_parallelism": 1, "argon2_max_concurrency": 2}
    values.update(overrides)
    return Settings(justbot_env=Environment.TEST, **values)


_SERVICES: list[PasswordService] = []


def make_service(settings: Settings) -> PasswordService:
    svc = PasswordService.from_settings(settings)
    _SERVICES.append(svc)
    return svc


@pytest.fixture(autouse=True)
def _close_services():
    yield
    while _SERVICES:
        _SERVICES.pop().close()


def strong_password() -> str:
    return "Tz-" + secrets.token_urlsafe(16)


@pytest.mark.parametrize(
    ("password", "violation"),
    [
        ("a" * 11, PolicyViolation.TOO_SHORT),
        ("x" * (MAX_BYTES + 1), PolicyViolation.TOO_LONG),
        ("ş" * 65, PolicyViolation.TOO_LONG),  # 65 characters, 130 bytes
        ("qwerty123456", PolicyViolation.BREACHED),
        ("QWERTY123456", PolicyViolation.BREACHED),  # case-insensitive
        ("1q2w3e4r5t6y", PolicyViolation.BREACHED),
        ("Valid-Length-" + LONE_SURROGATE, PolicyViolation.INVALID),
    ],
)
def test_policy_rejects(password: str, violation: PolicyViolation) -> None:
    with pytest.raises(PasswordPolicyError) as err:
        check_policy(password)
    assert err.value.violation is violation


@pytest.mark.parametrize("password", ["Kalem-Defter-42", "ş" * 64, "x" * MAX_BYTES, "a" * 11 + "ğ"])
def test_policy_accepts(password: str) -> None:
    check_policy(password)


def test_breached_list_file_is_intact_and_sorted() -> None:
    data = BREACHED_LIST_PATH.read_bytes()
    assert hashlib.sha256(data).hexdigest() == BREACHED_LIST_SHA256
    assert len(data) % BREACHED_DIGEST_BYTES == 0
    entries = [data[i : i + BREACHED_DIGEST_BYTES] for i in range(0, len(data), BREACHED_DIGEST_BYTES)]
    assert entries == sorted(set(entries)) and len(entries) > 90_000


def _build_script():
    spec = importlib.util.spec_from_file_location("build_breached_list", REPO / "scripts" / "build_breached_list.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@given(st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=40))
@example("İSTANBUL")
@example("ﬁle")  # NFKC ligature
def test_build_script_and_service_normalize_identically(value: str) -> None:
    script = _build_script()
    service_digest = hashlib.sha256(normalize_for_breach_check(value).encode("utf-8")).digest()[:BREACHED_DIGEST_BYTES]
    assert script.digest(value) == service_digest


@given(st.text(max_size=200))
@example(LONE_SURROGATE)
def test_policy_never_raises_anything_but_policy_errors(value: str) -> None:
    try:
        check_policy(value)
    except PasswordPolicyError:
        pass


async def test_hash_verify_round_trip_and_wrong_password() -> None:
    svc = make_service(fast_settings())
    password = strong_password()
    stored = await svc.hash(password)
    assert stored.startswith("$argon2id$")
    assert await svc.verify(stored, password)
    assert not await svc.verify(stored, password + "x")
    assert not await svc.verify("not-a-hash", password)
    assert not await svc.verify(stored, "x" * (MAX_BYTES + 1))
    assert not await svc.verify(stored, password + LONE_SURROGATE)


async def test_unicode_forms_verify_the_same() -> None:
    svc = make_service(fast_settings())
    composed = "Çağrı-Şifre-2026é"
    decomposed = unicodedata.normalize("NFD", composed)
    assert composed != decomposed
    stored = await svc.hash(composed)
    assert await svc.verify(stored, decomposed)


async def test_hash_refuses_policy_violations() -> None:
    svc = make_service(fast_settings())
    with pytest.raises(PasswordPolicyError):
        await svc.hash("qwerty123456")


async def test_needs_rehash_after_parameter_change() -> None:
    old = make_service(fast_settings())
    new = make_service(fast_settings(argon2_time_cost=3))
    stored = await old.hash(strong_password())
    assert not old.needs_rehash(stored)
    assert new.needs_rehash(stored)


async def test_needs_rehash_and_verify_tolerate_garbage_hashes() -> None:
    svc = make_service(fast_settings())
    for garbage in ("\x80", "$argon2id$v=19$m=1,t=1,p=1$€$€", "", "garbage"):
        assert svc.needs_rehash(garbage)
        assert not await svc.verify(garbage, strong_password())


async def test_concurrency_is_capped_and_event_loop_stays_responsive() -> None:
    svc = make_service(fast_settings(argon2_max_concurrency=2))
    active = peak = 0
    inner = svc.hasher

    class Tracking:
        def hash(self, value: str) -> str:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                return inner.hash(value)
            finally:
                active -= 1

        def __getattr__(self, name: str):
            return getattr(inner, name)

    svc.hasher = Tracking()  # type: ignore[assignment]
    ticks = 0
    stop = asyncio.Event()

    async def ticker() -> None:
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0.001)

    tick_task = asyncio.create_task(ticker())
    await asyncio.gather(*(svc.hash(strong_password()) for _ in range(6)))
    stop.set()
    await tick_task
    assert peak == 2  # never more than the cap, and the cap is actually used
    assert ticks > 5  # the loop kept running while hashes were computed


class _Counting:
    """Wraps a PasswordHasher and counts calls to verify/hash."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.verifies = 0

    def verify(self, *args):
        self.verifies += 1
        return self.inner.verify(*args)

    def __getattr__(self, name: str):
        return getattr(self.inner, name)


async def test_dummy_verify_mirrors_verify_work_for_every_input() -> None:
    """Regression: an oversized password was refused instantly for real accounts
    but cost a full Argon2 verify for unknown ones (user enumeration by timing)."""
    svc = make_service(fast_settings())
    assert svc._dummy_hash.startswith("$argon2id$")  # prepared at startup, not on first use
    counting = _Counting(svc.hasher)
    svc.hasher = counting  # type: ignore[assignment]
    stored = svc._dummy_hash
    for password in ("x" * (MAX_BYTES + 1), "Valid-Length-" + LONE_SURROGATE, strong_password()):
        before = counting.verifies
        await svc.verify(stored, password)
        real_cost = counting.verifies - before
        before = counting.verifies
        await svc.dummy_verify(password)
        assert counting.verifies - before == real_cost, password[:10]


async def test_cancelled_requests_cannot_exceed_the_concurrency_cap() -> None:
    """Regression: with a semaphore, a cancelled awaiter freed its slot while its
    thread kept hashing; a disconnect flood could run unbounded hashes."""
    svc = make_service(fast_settings(argon2_max_concurrency=2))
    active = peak = 0
    inner = svc.hasher

    class Tracking:
        def hash(self, value: str) -> str:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                return inner.hash(value)
            finally:
                active -= 1

        def __getattr__(self, name: str):
            return getattr(inner, name)

    svc.hasher = Tracking()  # type: ignore[assignment]
    tasks = [asyncio.create_task(svc.hash(strong_password())) for _ in range(12)]
    await asyncio.sleep(0.005)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.to_thread(svc.close)  # wait for whatever already started
    assert peak <= 2


def test_breached_list_is_loaded_at_startup() -> None:
    from app.services.auth import passwords

    passwords._breached_digests.cache_clear()
    make_service(fast_settings())
    assert passwords._breached_digests.cache_info().currsize == 1


def test_build_script_ignores_a_byte_order_mark(tmp_path: Path) -> None:
    script = _build_script()
    src = tmp_path / "list.txt"
    src.write_bytes(b"\xef\xbb\xbf" + "startfinding\nother-password\n".encode())  # UTF-8 BOM first
    out = tmp_path / "out.bin"
    script.main(src, out)
    assert script.digest("startfinding") in {out.read_bytes()[i : i + 16] for i in range(0, 32, 16)}


@settings(max_examples=10, deadline=None)
@given(st.text(min_size=1, max_size=300))
@example("\x80")  # found by Hypothesis: a non-ASCII stored hash raised UnicodeEncodeError
@example(LONE_SURROGATE)
def test_verify_never_raises_on_arbitrary_input(value: str) -> None:
    svc = make_service(fast_settings())
    assert asyncio.run(svc.verify(value, value)) is False


def test_config_refuses_weak_or_oversized_argon2() -> None:
    from pydantic import ValidationError

    for bad in (
        {"argon2_time_cost": 1},
        {"argon2_memory_kib": 8192},
        {"argon2_memory_kib": 262_144, "argon2_max_concurrency": 4},
    ):
        with pytest.raises(ValidationError):
            Settings(justbot_env=Environment.TEST, **bad)


def test_is_breached_is_case_insensitive() -> None:
    assert is_breached("startfinding") and is_breached("StartFinding")
    assert not is_breached(strong_password())
