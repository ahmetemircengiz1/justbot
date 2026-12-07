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
