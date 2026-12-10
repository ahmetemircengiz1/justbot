"""The one exception a parser raises for a user-facing failure."""

from __future__ import annotations

from app.protocol import ERROR_CODES


class ParseError(Exception):
    """An expected failure with a user-facing job code (an encrypted PDF, an empty document)."""

    def __init__(self, code: str) -> None:
        if code not in ERROR_CODES:
            raise ValueError("unknown parse error code")
        super().__init__(code)
        self.code = code
