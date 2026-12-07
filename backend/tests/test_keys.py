# covers: SEC-046
"""HKDF key derivation and keyed IP hashing."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from app.security.keys import (
    ACCESS_TOKEN_PURPOSE,
    IP_HASH_PURPOSE,
    IpHasher,
    MissingSecretError,
    derive_key,
    hkdf_sha256,
)


def test_hkdf_matches_rfc5869_case_1() -> None:
    okm = hkdf_sha256(
        bytes([0x0B] * 22),
        salt=bytes(range(0x00, 0x0D)),
        info=bytes(range(0xF0, 0xFA)),
        length=42,
    )
    assert okm.hex() == (
        "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865"
    )


def test_hkdf_matches_rfc5869_case_3_empty_salt_and_info() -> None:
    okm = hkdf_sha256(bytes([0x0B] * 22), info=b"", length=42)
    assert okm.hex() == (
        "8da4e775a563c18f715f802a063c5a31b8a11f5c5ee1879ec3454e5f3c738d2d9d201395faa4b61a96c8"
    )


def test_hkdf_refuses_out_of_range_length() -> None:
    with pytest.raises(ValueError):
        hkdf_sha256(b"k", info=b"", length=0)
    with pytest.raises(ValueError):
        hkdf_sha256(b"k", info=b"", length=255 * 32 + 1)


def test_purposes_get_unrelated_keys() -> None:
    access = derive_key("master-secret-value", ACCESS_TOKEN_PURPOSE)
    ip = derive_key("master-secret-value", IP_HASH_PURPOSE)
    assert len(access) == len(ip) == 32
    assert access != ip
    assert derive_key("another-master-value", ACCESS_TOKEN_PURPOSE) != access


def test_empty_master_secret_is_refused() -> None:
    with pytest.raises(MissingSecretError):
        derive_key("", ACCESS_TOKEN_PURPOSE)


def test_ip_hash_is_keyed_and_never_the_raw_address() -> None:
    key = derive_key("master-secret-value", IP_HASH_PURPOSE)
    hasher = IpHasher(key)
    digest = hasher("203.0.113.7")
    assert digest is not None and len(digest) == 64 and "203" not in digest
    assert digest == hmac.new(key, b"203.0.113.7", hashlib.sha256).hexdigest()
    # Without the key, the plain hash of the address does not match.
    assert digest != hashlib.sha256(b"203.0.113.7").hexdigest()
    assert IpHasher(derive_key("other-master-value", IP_HASH_PURPOSE))("203.0.113.7") != digest
    assert hasher(None) is None and hasher("") is None


def test_session_service_starts_without_secret_in_local_and_test() -> None:
    """Regression: an unset SESSION_SECRET made local/test startup fail inside the lifespan."""
    from app.clock import system_clock
    from app.config import Environment, Settings
    from app.services.auth.sessions import SessionService

    for env in (Environment.LOCAL, Environment.TEST):
        SessionService.from_settings(Settings(justbot_env=env), db=None, clock=system_clock)  # type: ignore[arg-type]
