# covers: SEC-046
"""Property tests for the panel token parsers: round trip, tamper rejection, no exceptions."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.auth.tokens import (
    ACCESS_TOKEN_LENGTH,
    AccessClaims,
    AccessTokenCodec,
    new_refresh_token,
    refresh_token_digest,
)

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
codec = AccessTokenCodec(KEY)

uuids = st.uuids()
lifetimes = st.integers(min_value=1, max_value=15 * 60)


def _claims(user: uuid.UUID, family: uuid.UUID, ttl: int) -> AccessClaims:
    return AccessClaims(user, family, NOW, NOW + timedelta(seconds=ttl))


@given(uuids, uuids, lifetimes)
def test_access_token_round_trips(user: uuid.UUID, family: uuid.UUID, ttl: int) -> None:
    token = codec.encode(_claims(user, family, ttl))
    assert len(token) == ACCESS_TOKEN_LENGTH
    decoded = codec.decode(token, now=NOW)
    assert decoded == _claims(user, family, ttl)


@given(uuids, uuids, lifetimes)
def test_access_token_expires(user: uuid.UUID, family: uuid.UUID, ttl: int) -> None:
    token = codec.encode(_claims(user, family, ttl))
    assert codec.decode(token, now=NOW + timedelta(seconds=ttl)) is None


@given(uuids, uuids, lifetimes)
def test_access_token_from_another_key_is_rejected(user: uuid.UUID, family: uuid.UUID, ttl: int) -> None:
    token = AccessTokenCodec(OTHER_KEY).encode(_claims(user, family, ttl))
    assert codec.decode(token, now=NOW) is None


@given(uuids, uuids, st.data())
def test_any_single_character_change_is_rejected(user: uuid.UUID, family: uuid.UUID, data: st.DataObject) -> None:
    token = codec.encode(_claims(user, family, 600))
    index = data.draw(st.integers(min_value=0, max_value=len(token) - 1))
    replacement = data.draw(st.characters(codec="utf-8").filter(lambda c: c != token[index]))
    tampered = token[:index] + replacement + token[index + 1 :]
    assert codec.decode(tampered, now=NOW) is None


@given(uuids, uuids)
def test_alg_none_and_version_swaps_are_rejected(user: uuid.UUID, family: uuid.UUID) -> None:
    token = codec.encode(_claims(user, family, 600))
    _, payload, tag = token.split(".")
    for forged in (f"v0.{payload}.{tag}", f"v2.{payload}.{tag}", f"v1.{payload}.", f"none.{payload}.{tag}", f"v1.{payload}"):
        assert codec.decode(forged, now=NOW) is None


@given(st.one_of(st.none(), st.text(), st.text(alphabet="v1.ABCabc012_-", min_size=100, max_size=120)))
@example("v1." + "A" * 64 + "." + "A" * 43)
@example("v1." + "A" * 64 + "." + "A" * 42 + "B")
def test_access_decoder_never_raises(token: str | None) -> None:
    assert codec.decode(token, now=NOW) is None


def test_extreme_timestamps_do_not_raise() -> None:
    import base64
    import hashlib as _h
    import hmac
    import struct

    payload = struct.pack(">16s16sqq", b"\x00" * 16, b"\x00" * 16, -(2**62), 2**62)
    body = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
    signed = f"v1.{body}"
    tag = base64.urlsafe_b64encode(hmac.new(KEY, signed.encode(), _h.sha256).digest()).rstrip(b"=").decode()
    assert codec.decode(f"{signed}.{tag}", now=NOW) is None


def test_short_keys_are_refused() -> None:
    import pytest

    with pytest.raises(ValueError):
        AccessTokenCodec(b"short")


@given(st.just(None))
def test_refresh_tokens_round_trip_to_their_digest(_: None) -> None:
    token, digest = new_refresh_token()
    assert refresh_token_digest(token) == digest
    assert len(digest) == 32


@given(st.one_of(st.none(), st.text(), st.text(alphabet="ABCabc012_-", min_size=43, max_size=43)))
@example("A" * 42 + "B")
@example("A" * 43 + "\n")
def test_refresh_parser_never_raises(token: str | None) -> None:
    digest = refresh_token_digest(token)
    assert digest is None or (len(digest) == 32 and digest == hashlib.sha256(_raw(token)).digest())


def _raw(token: str | None) -> bytes:
    import base64

    assert token is not None
    return base64.urlsafe_b64decode(token + "=")


def test_sub_second_lifetime_still_decodes() -> None:
    """Regression: truncating both timestamps made issued == expires, an undecodable token."""
    issued = NOW + timedelta(milliseconds=300)
    token = codec.encode(AccessClaims(uuid.UUID(int=1), uuid.UUID(int=2), issued, NOW + timedelta(milliseconds=900)))
    claims = codec.decode(token, now=issued)
    assert claims is not None
    assert claims.expires_at >= NOW + timedelta(milliseconds=900)
