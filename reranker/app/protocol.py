"""Request validation for POST /rerank.

Body: {"query": str, "passages": [str, ...]}. Answer: {"scores": [float, ...]}, one per passage
in the order given (the caller sorts). Anything else is a 400 with a fixed code; no input text
is ever echoed back.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from app.config import Settings


class BadRequest(ValueError):
    """The request is refused with this code (never with the input in the message)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RerankRequest:
    query: str
    passages: tuple[str, ...]


def parse_request(body: bytes, settings: Settings) -> RerankRequest:
    if len(body) > settings.max_body_bytes:
        raise BadRequest("too_large")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise BadRequest("invalid_json") from None
    if not isinstance(data, dict) or set(data) != {"query", "passages"}:
        raise BadRequest("invalid_shape")
    query, passages = data["query"], data["passages"]
    if not isinstance(query, str) or not query.strip() or len(query) > settings.max_query_chars:
        raise BadRequest("invalid_query")
    if not isinstance(passages, list) or not 1 <= len(passages) <= settings.max_passages:
        raise BadRequest("invalid_passages")
    if not all(isinstance(p, str) and len(p) <= settings.max_passage_chars for p in passages):
        raise BadRequest("invalid_passages")
    return RerankRequest(query, tuple(passages))
