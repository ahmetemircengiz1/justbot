"""Request validation for POST /rerank.

Body: {"query": str, "passages": [str, ...], "budget_ms": int (optional)}. `budget_ms` is how
long the caller will wait, counted from when the request arrived; past it the scoring stops and
the answer is 504 `deadline`. Answer: {"scores": [float, ...]}, one per passage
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
    budget_ms: int | None = None


def parse_request(body: bytes, settings: Settings) -> RerankRequest:
    if len(body) > settings.max_body_bytes:
        raise BadRequest("too_large")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise BadRequest("invalid_json") from None
    if not isinstance(data, dict) or not {"query", "passages"} <= set(data) <= {"query", "passages", "budget_ms"}:
        raise BadRequest("invalid_shape")
    budget = data.get("budget_ms")
    if budget is not None and (
        not isinstance(budget, int) or isinstance(budget, bool) or not 1 <= budget <= settings.max_budget_ms
    ):
        raise BadRequest("invalid_budget")
    query, passages = data["query"], data["passages"]
    if not isinstance(query, str) or not query.strip() or len(query) > settings.max_query_chars:
        raise BadRequest("invalid_query")
    if not isinstance(passages, list) or not 1 <= len(passages) <= settings.max_passages:
        raise BadRequest("invalid_passages")
    if not all(isinstance(p, str) and len(p) <= settings.max_passage_chars for p in passages):
        raise BadRequest("invalid_passages")
    return RerankRequest(query, tuple(passages), budget)
