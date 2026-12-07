"""Property tests for request-input helpers: no input may crash them."""

# covers: CON-031, API-004, SEC-080, SEC-093, ARC-041

from __future__ import annotations

import httpx
from hypothesis import example, given
from hypothesis import strategies as st

from app.config import secret_problem
from app.i18n.messages import negotiate_language
from app.logging_setup import redact
from app.middleware import accept_request_id
from app.services.http import host_allowed


@given(st.one_of(st.none(), st.text(max_size=300)))
def test_accept_language_always_yields_supported_language(header) -> None:
    assert negotiate_language(header) in ("tr", "en")


@given(st.one_of(st.none(), st.text(max_size=200)))
@example("abcdefgh\n")
def test_request_id_is_always_safe(raw) -> None:
    rid = accept_request_id(raw)
    assert 8 <= len(rid) <= 64
    assert all(c.isascii() and (c.isalnum() or c in "._-") for c in rid)


@given(st.text(max_size=500))
def test_redaction_is_idempotent(text: str) -> None:
    once = redact(text)
    assert redact(once) == once


@given(st.text(max_size=200))
def test_secret_check_never_raises(value: str) -> None:
    result = secret_problem(value)
    assert result is None or isinstance(result, str)


@given(st.text(max_size=200))
def test_host_check_never_raises_on_odd_urls(raw: str) -> None:
    try:
        url = httpx.URL(raw)
    except Exception:
        return
    assert host_allowed(url, ["generativelanguage.googleapis.com"]) in (True, False)


_redis_password = st.text(
    alphabet=st.characters(codec="utf-8", exclude_categories=("Cs", "Cc", "Zs", "Zl", "Zp"), exclude_characters="\\\"'"),
    max_size=64,
).filter(lambda s: all(c.isprintable() and not c.isspace() for c in s))
_redis_host = st.one_of(
    st.ip_addresses().map(str),
    st.from_regex(r"\A[a-z0-9]([a-z0-9-]{0,20}[a-z0-9])?(\.[a-z0-9]{1,10}){0,2}\Z"),
)


@given(_redis_password, _redis_host, st.integers(1, 65535), st.integers(0, 15), st.booleans())
def test_redis_url_round_trips(password: str, host: str, port: int, db: int, tls: bool) -> None:
    from urllib.parse import unquote, urlsplit

    from app.config import Environment, Settings

    s = Settings(justbot_env=Environment.TEST, redis_password=password, redis_host=host, redis_port=port, redis_db=db, redis_tls=tls)
    parts = urlsplit(s.redis_url())
    assert parts.scheme == ("rediss" if tls else "redis")
    assert unquote(parts.password or "") == password
    assert parts.hostname == host.lower()
    assert parts.port == port and parts.path == f"/{db}"


@given(st.text(max_size=40))
def test_redis_settings_reject_or_accept_without_crashing(value: str) -> None:
    from pydantic import ValidationError

    from app.config import Environment, Settings

    try:
        Settings(justbot_env=Environment.TEST, redis_password=value, redis_host=value or "x")
    except ValidationError:
        pass
