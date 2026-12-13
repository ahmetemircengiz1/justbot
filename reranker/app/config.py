"""Reranker settings from the environment, bounded."""

from __future__ import annotations

import os
from dataclasses import dataclass

MIN_SECRET_CHARS = 32


def _int(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = int(raw)
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


@dataclass(frozen=True)
class Settings:
    port: int = 8800
    secret: str = ""
    model_dir: str = "/opt/model"
    threads: int = 2
    max_passages: int = 32
    max_query_chars: int = 2000
    max_passage_chars: int = 8000
    max_body_bytes: int = 512 * 1024
    max_tokens: int = 512  # per (question, passage) pair, longest-first truncation
    busy_wait_ms: int = 50  # a second request waits this long for the model, then is told "busy"
    # Passages are scored this many at a time; between batches the caller's budget is checked, so
    # the model is never held for more than one batch after the caller has given up.
    batch_size: int = 4
    max_budget_ms: int = 10_000
    read_timeout_seconds: int = 5


def from_environment() -> Settings:
    secret = os.environ.get("RERANKER_SECRET", "")
    if len(secret) < MIN_SECRET_CHARS:
        # The service is internal, but it still never runs open (SEC-001): no secret, no start.
        raise ValueError(f"RERANKER_SECRET must be at least {MIN_SECRET_CHARS} characters")
    return Settings(
        port=_int("RERANKER_PORT", 8800, 1, 65535),
        secret=secret,
        model_dir=os.environ.get("RERANKER_MODEL_DIR", "/opt/model"),
        threads=_int("RERANKER_THREADS", 2, 1, 32),
        max_passages=_int("RERANKER_MAX_PASSAGES", 32, 1, 128),
    )
