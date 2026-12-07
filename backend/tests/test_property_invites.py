# covers: SEC-041, API-006, SEC-040
"""Property tests for the invite input helpers: domains, addresses, tokens, cursors, mail headers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.i18n.mail import invite_message
from app.providers.smtp_mailer import SmtpMailer
from app.security.cursor import CursorCodec, Position
from app.services.identity.domains import email_allowed, normalize_domain, normalize_email
from app.services.identity.invites import invite_token_digest, new_invite_token

KEY = bytes(range(32))
LABEL = st.from_regex(r"[a-z0-9]([a-z0-9-]{0,10}[a-z0-9])?", fullmatch=True)
DOMAIN = st.lists(LABEL, min_size=1, max_size=3).map(lambda labels: ".".join(labels + ["edu", "tr"]))
LOCAL = st.from_regex(r"[a-z0-9]([a-z0-9._+-]{0,20}[a-z0-9])?", fullmatch=True).filter(lambda s: ".." not in s)


@given(st.text(max_size=300))
@example("ÜSKÜDAR.edu.tr")
@example("xn--.tr")
@example("a..b")
@example("1.2.3.4")
def test_normalize_domain_raises_only_value_error_and_is_idempotent(raw: str) -> None:
    try:
        value = normalize_domain(raw)
    except ValueError:
        return
    assert value == normalize_domain(value)
    assert value == value.lower() and value.isascii() and "*" not in value


@given(st.text(max_size=300))
@example("a@b.edu.tr\r\nBcc: x@evil.com")
@example('"quoted"@b.edu.tr')
def test_normalize_email_raises_only_value_error_and_is_header_safe(raw: str) -> None:
    try:
        value = normalize_email(raw)
    except ValueError:
        return
    assert value == normalize_email(value)
    assert value.count("@") == 1
    assert not any(c.isspace() or c in '<>"(),;:\\' for c in value)


@given(LOCAL, DOMAIN, st.lists(DOMAIN, max_size=4))
def test_email_allowed_means_exact_domain_match(local: str, domain: str, others: list[str]) -> None:
    email = f"{local}@{domain}"
    assert email_allowed(email, others + [domain.upper()])
    assert email_allowed(email, others) == (domain in others)
    # A parent or child domain never counts.
    assert not email_allowed(email, ["edu.tr"])
    assert not email_allowed(f"{local}@x.{domain}", [domain])
    assert not email_allowed(email, [])


@given(st.text(max_size=100), st.lists(st.text(max_size=50), max_size=5))
def test_email_allowed_never_raises(email: str, domains: list[str]) -> None:
    assert email_allowed(email, domains) in (True, False)


@given(st.one_of(st.none(), st.integers(), st.text(max_size=100), st.binary(max_size=60)))
def test_invite_token_digest_never_raises(value: object) -> None:
    digest = invite_token_digest(value)
    assert digest is None or len(digest) == 32


def test_invite_tokens_round_trip_and_differ() -> None:
    tokens = {new_invite_token()[0] for _ in range(50)}
    assert len(tokens) == 50
    token, digest = new_invite_token()
    assert invite_token_digest(token) == digest


@given(
    st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2200, 1, 1), timezones=st.just(UTC)),
    st.uuids(),
)
def test_cursor_round_trip_is_bound_to_its_list(at: datetime, item: uuid.UUID) -> None:
    codec = CursorCodec(KEY)
    at = at.replace(microsecond=at.microsecond)
    cursor = codec.encode("a", Position(at, item))
    decoded = codec.decode("a", cursor)
    assert decoded is not None and decoded.id == item
    assert abs(decoded.at - at) < timedelta(microseconds=2)
    assert codec.decode("b", cursor) is None
    assert CursorCodec(bytes(32)).decode("a", cursor) is None


@given(st.one_of(st.none(), st.text(max_size=200)))
def test_cursor_decode_never_raises(raw: str | None) -> None:
    assert CursorCodec(KEY).decode("a", raw) is None or isinstance(raw, str)


@given(st.integers(0, 39), st.integers(0, 255))
def test_tampered_cursor_is_refused(index: int, byte: int) -> None:
    import base64

    codec = CursorCodec(KEY)
    cursor = codec.encode("a", Position(datetime(2026, 12, 7, tzinfo=UTC), uuid.UUID(int=7)))
    raw = bytearray(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    if raw[index] == byte:
        return
    raw[index] = byte
    forged = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
    assert codec.decode("a", forged) is None


@given(LOCAL, DOMAIN, st.text(min_size=1, max_size=120).filter(str.isprintable))
def test_invite_mail_always_builds_a_header_safe_message(local: str, domain: str, name: str) -> None:
    mailer = SmtpMailer(host="mail.test", port=25, security="none", sender="no-reply@justbot.test")
    message = invite_message(
        to=normalize_email(f"{local}@{domain}"),
        institution_name=name,
        role="owner",
        link="https://panel.test/invite#" + "A" * 43,
        expires_at=datetime(2026, 12, 10, tzinfo=UTC),
    )
    mail = mailer._build(message)
    assert mail["To"] == message.to
    assert "\n" not in mail["Subject"]


def test_header_injection_is_refused_by_the_mail_builder() -> None:
    mailer = SmtpMailer(host="mail.test", port=25, security="none", sender="no-reply@justbot.test")
    message = invite_message(
        to="a@b.edu.tr\r\nBcc: x@evil.com",
        institution_name="X",
        role="owner",
        link="https://panel.test/invite#x",
        expires_at=datetime(2026, 12, 10, tzinfo=UTC),
    )
    with pytest.raises(ValueError):
        mailer._build(message)
