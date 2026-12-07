# covers: SEC-044
"""TOTP primitives against the RFC test vectors; secret box; recovery codes."""

from __future__ import annotations

import base64
import uuid
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from app.services.auth import totp

RFC_SECRET = b"12345678901234567890"


@pytest.mark.parametrize(
    ("counter", "expected"),
    list(enumerate(["755224", "287082", "359152", "969429", "338314", "254676", "287922", "162583", "399871", "520489"])),
)
def test_hotp_matches_rfc4226_appendix_d(counter: int, expected: str) -> None:
    assert totp.hotp(RFC_SECRET, counter) == expected


@pytest.mark.parametrize(
    ("unix_time", "expected"),
    [(59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"), (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130")],
)
def test_totp_matches_rfc6238_appendix_b_sha1(unix_time: int, expected: str) -> None:
    assert totp.hotp(RFC_SECRET, totp.step_at(unix_time), digits=8) == expected


def test_drift_window_is_one_step_each_way() -> None:
    secret = totp.new_secret()
    now = 1_765_000_000.0
    step = totp.step_at(now)
    for delta in (-1, 0, 1):
        assert totp.matching_step(secret, totp.hotp(secret, step + delta), now) == step + delta
    for delta in (-3, -2, 2, 3):
        code = totp.hotp(secret, step + delta)
        # A far code can collide with an in-window one by chance; only then may it match.
        in_window = {totp.hotp(secret, step + d) for d in (-1, 0, 1)}
        assert (totp.matching_step(secret, code, now) is None) == (code not in in_window)


@pytest.mark.parametrize("code", ["", "12345", "1234567", "12345a", " 123456", "١٢٣٤٥٦", "123 456", None])
def test_malformed_codes_never_match(code) -> None:
    assert totp.matching_step(totp.new_secret(), code, 1_765_000_000.0) is None


def test_provisioning_uri_carries_the_parameters() -> None:
    secret = totp.new_secret()
    uri = urlparse(totp.provisioning_uri(secret, "owner@example.edu.tr"))
    assert uri.scheme == "otpauth" and uri.netloc == "totp"
    assert unquote(uri.path) == "/justbot:owner@example.edu.tr"
    query = parse_qs(uri.query)
    padded = query["secret"][0] + "=" * (-len(query["secret"][0]) % 8)
    assert base64.b32decode(padded) == secret
    assert query["issuer"] == ["justbot"] and query["digits"] == ["6"] and query["period"] == ["30"]


def test_secret_box_round_trip_and_binding() -> None:
    box = totp.SecretBox(bytes(range(32)))
    alice, bob = uuid.uuid4(), uuid.uuid4()
    secret = totp.new_secret()
    sealed = box.seal(alice, secret)
    assert secret not in sealed
    assert box.open(alice, sealed) == secret
    assert box.seal(alice, secret) != sealed  # fresh nonce each time
    # Bound to the user: a ciphertext moved to another row does not open.
    assert box.open(bob, sealed) is None
    assert totp.SecretBox(bytes(range(1, 33))).open(alice, sealed) is None
    tampered = sealed[:-1] + bytes([sealed[-1] ^ 1])
    assert box.open(alice, tampered) is None
    for broken in (None, b"", b"\x02" + sealed[1:], sealed[:20]):
        assert box.open(alice, broken) is None


def test_secret_box_needs_a_256_bit_key() -> None:
    with pytest.raises(ValueError):
        totp.SecretBox(b"short")


def test_recovery_codes_are_unique_and_normalize() -> None:
    codes = totp.new_recovery_codes()
    assert len(codes) == len(set(codes)) == 10
    key = bytes(32)
    for code in codes:
        assert len(code) == 11 and code[5] == "-"
        digest = totp.recovery_code_hash(key, code)
        assert digest is not None and len(digest) == 32
        assert totp.recovery_code_hash(key, code.lower().replace("-", " ")) == digest
        assert totp.recovery_code_hash(bytes([1] * 32), code) != digest


@pytest.mark.parametrize("code", ["", "ABCDE", "ABCDE-FGHIJK", "ABCDE-FGHIO", "ABCDE-FGHI!", "A" * 40])
def test_malformed_recovery_codes_are_refused(code: str) -> None:
    assert totp.recovery_code_hash(bytes(32), code) is None
