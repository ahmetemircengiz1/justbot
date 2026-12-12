from __future__ import annotations

import json

import pytest

from app.config import MIN_SECRET_CHARS, Settings, from_environment
from app.protocol import BadRequest, parse_request
from app.scorer import sigmoid

SETTINGS = Settings(secret="s" * 32, max_passages=3, max_query_chars=10, max_passage_chars=20, max_body_bytes=500)


def body(value) -> bytes:
    return json.dumps(value).encode()


def test_a_valid_request_is_read_in_order() -> None:
    request = parse_request(body({"query": "staj", "passages": ["a", "b"]}), SETTINGS)
    assert request.query == "staj" and request.passages == ("a", "b") and request.budget_ms is None
    assert parse_request(body({"query": "q", "passages": ["a"], "budget_ms": 400}), SETTINGS).budget_ms == 400


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"\xff", "invalid_json"),
        (b"{", "invalid_json"),
        (b"[1]", "invalid_shape"),
        (body({"query": "q"}), "invalid_shape"),
        (body({"query": "q", "passages": ["a"], "extra": 1}), "invalid_shape"),
        (body({"query": " ", "passages": ["a"]}), "invalid_query"),
        (body({"query": 1, "passages": ["a"]}), "invalid_query"),
        (body({"query": "q" * 11, "passages": ["a"]}), "invalid_query"),
        (body({"query": "q", "passages": []}), "invalid_passages"),
        (body({"query": "q", "passages": ["a"] * 4}), "invalid_passages"),
        (body({"query": "q", "passages": ["a", 1]}), "invalid_passages"),
        (body({"query": "q", "passages": ["p" * 21]}), "invalid_passages"),
        (body({"query": "q", "passages": ["a"], "budget_ms": 0}), "invalid_budget"),
        (body({"query": "q", "passages": ["a"], "budget_ms": 10_001}), "invalid_budget"),
        (body({"query": "q", "passages": ["a"], "budget_ms": True}), "invalid_budget"),
        (body({"query": "q", "passages": ["a"], "budget_ms": 4.5}), "invalid_budget"),
        (body({"query": "q", "passages": ["a"], "budget_ms": "400"}), "invalid_budget"),
        (b"x" * 501, "too_large"),
        (b"[" * 200_000, "too_large"),
    ],
)
def test_anything_else_is_refused_with_a_code(raw: bytes, code: str) -> None:
    with pytest.raises(BadRequest) as refused:
        parse_request(raw, SETTINGS)
    assert refused.value.code == code and str(refused.value) == code  # never the input


def test_deep_nesting_is_refused_not_crashed() -> None:
    with pytest.raises(BadRequest):
        parse_request(b"[" * 400 + b"]" * 400, Settings(secret="s" * 32))


def test_no_secret_no_start(monkeypatch) -> None:
    monkeypatch.setenv("RERANKER_SECRET", "x" * (MIN_SECRET_CHARS - 1))
    with pytest.raises(ValueError):
        from_environment()
    monkeypatch.setenv("RERANKER_SECRET", "x" * MIN_SECRET_CHARS)
    monkeypatch.setenv("RERANKER_THREADS", "99")
    with pytest.raises(ValueError):
        from_environment()
    monkeypatch.setenv("RERANKER_THREADS", "4")
    assert from_environment().threads == 4


def test_sigmoid_is_stable_at_the_extremes() -> None:
    assert sigmoid(0) == 0.5 and sigmoid(1000) == 1.0 and sigmoid(-1000) == 0.0
