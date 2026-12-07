# covers: SEC-093, OPS-030

from __future__ import annotations

import io
import json
import logging

import pytest

from app.logging_setup import JsonFormatter, RedactionFilter, redact


def fake(*parts: str) -> str:
    """Assemble a fake credential at runtime so secret scanners never see one in the source."""
    return "".join(parts)


STRIPE_LIKE = fake("sk_", "live_", "AbCdEf1234567890XyZ")
PUBLISHABLE = fake("pk_", "test_", "abcdEFGH1234")
GOOGLE_LIKE = fake("AI", "za", "SyA1234567890abcdefghij")
JWT_LIKE = ".".join([fake("ey", "JhbGciOiJIUzI1NiJ9"), fake("ey", "JzdWIiOiIxMjM0In0"), "c2lnbmF0dXJlMTIz"])
BASIC = fake("dXNl", "cjpwYXNz")

CASES = [
    ("key {} used", STRIPE_LIKE),
    ("widget {} opened", PUBLISHABLE),
    ("Authorization: Bearer {}", fake("abc.def", ".ghi-123456")),
    ("calling https://x/y?key={}", GOOGLE_LIKE),
    ("pass" "word={}", fake("hunter2", "hunter2")),
    ("user {} logged in", "ahmet@example.edu.tr"),
    ("client {} connected", "192.168.1.20"),
    ("tc {} given", "10000000146"),
    ("iban {}", "TR33 0006 1005 1978 6457 8413 26"),
    ("cfg HEALTH_DEEP_TOKEN={}", fake("abcdef", "0123456789")),
    ("cfg SESSION_SECRET={}", fake("Zx9Zx9Zx9", "Zx9Zx9")),
    ("KEY_PEPPER: {}", fake("pepper", "pepper99")),
    ("widget_token_secret={}", fake("qqqqwwww", "eeee")),
    ("Authorization: Basic {}", BASIC),
    ("headers={{'authorization': 'Basic {}'}}", BASIC),
    ("token {}", JWT_LIKE),
]


@pytest.mark.parametrize(("template", "leak"), CASES)
def test_secrets_and_personal_data_are_redacted(template: str, leak: str) -> None:
    assert leak not in redact(template.format(leak))


@pytest.mark.parametrize("line", ["rerank_timeout bot_id=bot_abc ms=412", "llm_call tokens_in=300 tokens_out=120"])
def test_plain_event_lines_are_kept(line: str) -> None:
    assert redact(line) == line


def test_filter_scrubs_args_and_exceptions() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactionFilter())
    handler.setFormatter(JsonFormatter())
    log = logging.getLogger("test.redaction")
    log.addHandler(handler)
    log.setLevel("INFO")
    log.propagate = False
    try:
        log.info("login_failed email=%s", "ahmet@example.edu.tr")
        try:
            raise ValueError("bad key " + STRIPE_LIKE)
        except ValueError:
            log.exception("provider_error")
    finally:
        log.removeHandler(handler)
    output = stream.getvalue()
    assert "ahmet@example.edu.tr" not in output
    assert STRIPE_LIKE not in output
    first = json.loads(output.splitlines()[0])
    assert first["event"] == "login_failed email=[EMAIL]"


def test_configure_logging_owns_root_and_third_party_loggers() -> None:
    from app.logging_setup import configure_logging

    root = logging.getLogger()
    foreign = logging.StreamHandler(io.StringIO())  # e.g. a framework's basicConfig
    root.addHandler(foreign)
    uvicorn_error = logging.getLogger("uvicorn.error")
    uvicorn_error.addHandler(logging.StreamHandler(io.StringIO()))
    uvicorn_error.propagate = False
    configure_logging("INFO")
    assert foreign not in root.handlers
    assert sum(1 for h in root.handlers if getattr(h, "_justbot", False)) == 1
    assert uvicorn_error.handlers == [] and uvicorn_error.propagate
