"""Test console response models (Spec 05 section 6.1, issue #109)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from app.services.chat.console import ConsoleAnswer


class SuggestionOut(BaseModel):
    title: str
    document_id: str | None
    url: str | None
    excerpt: str | None


class RefusalOut(BaseModel):
    message: str
    contact_heading: str | None
    contact_info: str | None
    suggestions_heading: str | None
    suggestions: list[SuggestionOut]


class CitationOut(BaseModel):
    n: int
    id: str | None
    title: str | None
    article_no: str | None
    page: int | None
    date: str | None
    url: str | None
    snippet: str | None


class PassageOut(BaseModel):
    document_id: str | None
    document_title: str | None
    ordinal: int | None
    score: float | None
    similarity: float | None
    rerank_score: float | None


class TraceOut(BaseModel):
    """The pipeline's trace without question or answer text (RAG-001): ids, scores, versions,
    counts and timings."""

    pipeline: str
    query_class: str | None
    cache_hit: bool
    prompt_version: str | None
    model_id: str | None
    tokens_in: int
    tokens_out: int
    ttft_ms: int | None
    total_ms: int
    timings_ms: dict[str, int]
    over_budget: list[str]
    flags: list[str]
    passages: list[PassageOut]


class ConsoleOut(BaseModel):
    answer: str
    refused: bool
    reason: str | None
    refusal: RefusalOut | None
    citations: list[CitationOut]
    pii_masked: bool
    language: str
    trace: TraceOut


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _page(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def console_out(answer: ConsoleAnswer) -> ConsoleOut:
    t = answer.trace
    return ConsoleOut(
        answer=answer.text,
        refused=answer.refused,
        reason=answer.reason,
        refusal=RefusalOut.model_validate(answer.refusal) if answer.refusal is not None else None,
        # A cached row may hold entries that are not objects (old or corrupt): they are skipped, as
        # the orchestrator skips them, rather than failing the whole answer.
        citations=[
            CitationOut(
                n=n,
                id=_str(c.get("id")),
                title=_str(c.get("title")),
                article_no=_str(c.get("article_no")),
                page=_page(c.get("page")),
                date=_str(c.get("date")),
                url=_str(c.get("url")),
                snippet=_str(c.get("snippet")),
            )
            for n, c in enumerate((c for c in answer.citations if isinstance(c, Mapping)), 1)
        ],
        pii_masked=answer.pii_masked,
        language=answer.language,
        trace=TraceOut(
            pipeline=t.pipeline_j,
            query_class=t.query_class_i,
            cache_hit=t.cache_hit,
            prompt_version=t.prompt_version,
            model_id=t.model_id,
            tokens_in=t.tokens_in,
            tokens_out=t.tokens_out,
            ttft_ms=t.ttft_ms,
            total_ms=t.total_ms,
            timings_ms={str(k): int(v) for k, v in t.timings_ms.items()},
            over_budget=list(t.over_budget),
            flags=list(t.flags),
            passages=[PassageOut(**p.__dict__) for p in answer.passages],
        ),
    )
