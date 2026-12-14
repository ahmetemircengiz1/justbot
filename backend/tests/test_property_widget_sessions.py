# covers: SEC-092, SEC-061
"""Property tests: the widget session token codec (#94)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from app.services.widgets.sessions import TOKEN_LENGTH, SessionClaims, SessionCodec, origin_digest

CODEC = SessionCodec(b"k" * 32)
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def claims(subject: bytes, origin: str | None, age: int, ttl: int) -> SessionClaims:
    started = NOW - timedelta(seconds=age)
    return SessionClaims(uuid.uuid4(), uuid.uuid4(), subject, origin_digest(origin), started, NOW, NOW + timedelta(seconds=ttl))


@given(st.text(max_size=400))
def test_any_text_is_a_session_or_none(value: str) -> None:
    assert CODEC.decode(value, now=NOW) is None


@given(st.binary(min_size=32, max_size=32), st.one_of(st.none(), st.just("https://www.ytu.edu.tr")),
       st.integers(0, 40_000), st.integers(1, 900))
def test_a_token_round_trips_and_binds_everything(subject: bytes, origin: str | None, age: int, ttl: int) -> None:
    original = claims(subject, origin, age, ttl)
    token = CODEC.encode(original)
    assert len(token) == TOKEN_LENGTH
    decoded = CODEC.decode(token, now=NOW)
    assert decoded is not None
    assert (decoded.widget_id, decoded.institution_id, decoded.subject, decoded.origin) == (
        original.widget_id, original.institution_id, subject, origin_digest(origin)
    )
    assert SessionCodec(b"j" * 32).decode(token, now=NOW) is None
    assert CODEC.decode(token, now=NOW + timedelta(seconds=ttl + 1)) is None


@given(st.binary(min_size=32, max_size=32), st.integers(0, TOKEN_LENGTH - 1), st.sampled_from("AQgw_-0z"))
def test_any_changed_character_breaks_the_token(subject: bytes, index: int, char: str) -> None:
    token = CODEC.encode(claims(subject, None, 0, 600))
    if token[index] == char:
        return
    assert CODEC.decode(token[:index] + char + token[index + 1 :], now=NOW) is None
