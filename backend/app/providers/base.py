"""Shared provider types (ARC-001).

Every external dependency sits behind a port so the RAG pipeline can degrade
gracefully (Spec 03 §13) and tests run without network. Errors are mapped to a
small closed set of kinds; callers decide fallback by kind, never by message.
"""

from __future__ import annotations

import re
from enum import StrEnum


class ProviderErrorKind(StrEnum):
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    BAD_REQUEST = "bad_request"
    BLOCKED = "blocked"  # provider safety filter refused the content
    QUOTA = "quota"  # our own budget/ledger refused the call (SEC-063)
    AUTH = "auth"
    EMPTY = "empty"  # the model finished without any answer text; the same call would end the same way


RETRYABLE_KINDS = frozenset({ProviderErrorKind.TIMEOUT, ProviderErrorKind.RATE_LIMITED, ProviderErrorKind.UNAVAILABLE})


class ProviderError(Exception):
    """A provider call failed. `detail` is for logs only (redacted) and never shown to users."""

    def __init__(self, kind: ProviderErrorKind, provider: str, detail: str = "", retry_after_s: float | None = None) -> None:
        super().__init__(f"{provider}: {kind.value}")
        self.kind = kind
        self.provider = provider
        self.detail = detail
        self.retry_after_s = retry_after_s
        # Tokens already billed when a call fails part way (an LLM TokenUsage), for the ledger
        # (SEC-063). None = unknown: the call may have been billed, the provider said nothing yet;
        # the ledger charges its estimate then, never zero.
        self.usage: object | None = None
        # Set when output was already passed on: a retry would repeat it, so the call is not retried.
        self.partial = False

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE_KINDS and not self.partial


def check_model_id(model_id: str) -> str:
    """Model ids are pinned to an exact version: no aliases such as `...-latest` (CON-028)."""
    if not model_id or model_id != model_id.strip():
        raise ValueError("model id must be a non-empty exact identifier")
    parts = [p for p in re.split(r"[^a-z0-9]+", model_id.lower()) if p]
    if not parts or "latest" in parts or model_id.lower() in {"default", "auto"}:
        raise ValueError(f"model id {model_id!r} is an alias; pin an exact version")
    if not any(c.isdigit() for c in parts[-1]):
        # e.g. `gemini-2.0-flash` floats to the newest stable build; `...-001` or a dated preview is pinned.
        raise ValueError(f"model id {model_id!r} has no version suffix; pin an exact version")
    return model_id
