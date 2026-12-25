"""Wire protocol between the worker and the sandbox (one request per connection).

On accepting a connection (only when it is free: one job at a time) the
sandbox first sends `{"v": 1, "ready": true}\\n`. The worker's time limit for
the job starts there, so waiting in the sandbox's queue never counts against it.

Request:  a JSON header line, then the body.
    {"v": 1, "op": "parse", "kind": "<kind>", "size": <bytes>}\\n  + <size> bytes
    {"v": 1, "op": "ping"}\\n
Response: a JSON header line, then the body when there is one.
    {"v": 1, "ok": true, "size": <bytes>}\\n  + <size> bytes of UTF-8 JSON
        ({"blocks": [...], "meta": {...}}, see app.blocks; for `page`, {"page": {...}}, see app.page)
    {"v": 1, "ok": false, "code": "<error code>"}\\n
    {"v": 1, "ok": true, "pong": true}\\n

The worker keeps a copy of these constants (backend/app/services/content/parser_client.py);
a contract test there keeps the two in step.
"""

from __future__ import annotations

import json
from typing import Any

VERSION = 1
MAX_HEADER_BYTES = 4096
KINDS = ("pdf", "docx", "txt", "md", "html", "note", "page")
# User-facing job codes the sandbox may answer with (Spec 02 §12).
ERROR_CODES = (
    "unsupported_type",
    "too_large",
    "too_many_pages",
    "archive_bomb",
    "encrypted_pdf",
    "parse_timeout",
    "ocr_failed",
    "empty_document",
    "corrupt_document",
    "internal",
)


class ProtocolError(Exception):
    """A malformed header; the connection is answered `internal` and closed."""


def encode_header(fields: dict[str, Any]) -> bytes:
    line = json.dumps({"v": VERSION, **fields}, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
    if len(line) > MAX_HEADER_BYTES:
        raise ProtocolError("header too long")
    return line


def decode_header(line: bytes) -> dict[str, Any]:
    if len(line) > MAX_HEADER_BYTES or not line.endswith(b"\n"):
        raise ProtocolError("header too long or unterminated")
    try:
        header = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        raise ProtocolError("header is not JSON") from None
    if not isinstance(header, dict) or type(header.get("v")) is not int or header["v"] != VERSION:
        raise ProtocolError("unknown protocol version")
    return header


def parse_request(header: dict[str, Any], max_input_bytes: int) -> tuple[str, str | None, int]:
    """(op, kind, size) of a checked request header."""
    op = header.get("op")
    if op == "ping":
        return "ping", None, 0
    if op != "parse":
        raise ProtocolError("unknown operation")
    kind, size = header.get("kind"), header.get("size")
    if kind not in KINDS:
        raise ProtocolError("unknown kind")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ProtocolError("bad size")
    if size > max_input_bytes:
        return "too_large", kind, size
    return "parse", kind, size
