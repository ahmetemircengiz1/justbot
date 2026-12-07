"""Single place that configures logging (CON-021, OPS-030, SEC-093).

Output is one JSON object per line. A redaction filter scrubs secrets and
personal data from every record before it is formatted: API keys, bearer and
basic credentials, any `*token*`/`*secret*`/`*password*`/`*pepper*`/`*session*`
assignment, e-mail addresses, IP addresses, Turkish ID-like numbers and IBANs.
User text must never be logged in the first place; this filter is the safety
net, not the mechanism.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

REDACTED = "[REDACTED]"

_SECRET_NAME = r"[\w-]*(?:api[_-]?key|token|secret|password|passwd|pepper|session|credential)[\w-]*"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Whole header values: everything after the header name up to the line end or a quote.
    (re.compile(r"(?i)\b(authorization|proxy-authorization|cookie|set-cookie)(\"?\s*[:=]\s*\"?)[^\r\n\"]+"), r"\1\2" + REDACTED),
    (re.compile(r"(?i)\b(bearer|basic|digest)\s+[A-Za-z0-9._~+/=\-]{6,}"), r"\1 " + REDACTED),
    (re.compile(r"\b(?:pk|sk)_(?:live|test)_[A-Za-z0-9]{8,}\b"), "[KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"), "[JWT]"),
    # name=value / name: value for any secret-like name, including compound env names
    # (SESSION_SECRET, HEALTH_DEEP_TOKEN, KEY_PEPPER). Pure numbers (tokens_in=300) are kept.
    (re.compile(r"(?i)(" + _SECRET_NAME + r")(\"?\s*[:=]\s*\"?)(?!\d+\b)[^\s\"',;&]+"), r"\1\2" + REDACTED),
    (re.compile(r"(?i)([?&](?:key|api_key|token|access_token|sig|signature)=)[^&\s]+"), r"\1" + REDACTED),
    (re.compile(r"\b[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+\b"), "[EMAIL]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[IP]"),
    (re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){4,7}[0-9a-fA-F]{1,4}\b"), "[IP]"),
    (re.compile(r"\b[1-9]\d{10}\b"), "[ID_NUMBER]"),
    (re.compile(r"(?i)\bTR\d{2}(?:\s?\d{4}){5}\s?\d{2}\b"), "[IBAN]"),
)


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactionFilter(logging.Filter):
    """Render the message, scrub it, and freeze the result (args are dropped)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a malformed log call must never crash the app
            message = str(record.msg)
        record.msg = redact(message)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        record.exc_info = None
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        request_id = request_id_var.get()
        if request_id:
            payload["request_id"] = request_id
        if record.exc_text:
            payload["exception"] = record.exc_text
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Idempotent; called by the API and by every worker/script entry point."""
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(RedactionFilter())
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    # We own the root logger: any handler a framework added (e.g. taskiq's plain-text
    # basicConfig) would bypass redaction, so all of them are replaced.
    # pytest's capture handlers are kept so test reports still show logs.
    for existing in list(root.handlers):
        if not type(existing).__module__.startswith("_pytest"):
            root.removeHandler(existing)
    handler._justbot = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(level.upper())
    # Uvicorn installs its own handlers before the app factory runs; route its records
    # through ours so they are JSON and redacted too (client IPs, request lines).
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "taskiq"):
        third_party = logging.getLogger(name)
        third_party.handlers.clear()
        third_party.propagate = True
    logging.getLogger("uvicorn.access").setLevel("WARNING")
