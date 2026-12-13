"""Answerability gate and the helpful refusal (RAG-050, RAG-051).

Before any LLM call: if the best rerank score is below `tau_answerable` (or, when the reranker was
skipped, the best vector similarity is below `tau_vec`), the question is refused without the LLM,
`refusal_reason = low_relevance`. The refusal always helps: the bot's contact info (when set) and
the titles of the two closest documents.

When neither score exists (no reranker answer and no vector arm, e.g. embedding and reranker both
down), the gate cannot judge relevance: with candidates the question goes on, flagged
`answerability_unknown`, and generation's own no-answer contract and grounding checks (RAG-091,
RAG-100) still apply; with no candidates it is refused.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.i18n.messages import Lang, answer_text
from app.services.rag.rerank import RerankResult
from app.services.rag.retrieval import Candidate

LOW_RELEVANCE = "low_relevance"
MAX_SUGGESTIONS = 2


@dataclass(frozen=True)
class GateSettings:
    rerank_threshold: float = 0.1
    vector_threshold: float = 0.6


def gate_settings(settings, bot_settings: Mapping[str, Any] | None = None) -> GateSettings:
    """Platform values from the config; a bot's own `answerable_rerank_threshold` /
    `answerable_vector_threshold` (0..1) win (ARC-042). Anything else in the bot row is ignored."""
    bot = bot_settings or {}
    return GateSettings(
        rerank_threshold=_unit(bot.get("answerable_rerank_threshold"), settings.answerable_rerank_threshold),
        vector_threshold=_unit(bot.get("answerable_vector_threshold"), settings.answerable_vector_threshold),
    )


def _unit(value: Any, default: float) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool) and 0.0 <= value <= 1.0:
        return float(value)
    return default


@dataclass(frozen=True)
class Verdict:
    answerable: bool
    basis: Literal["rerank", "vector", "none"]
    best: float | None  # the score that was compared, for the trace
    threshold: float | None
    reason: str | None = None  # refusal_reason when not answerable
    flags: tuple[str, ...] = ()


def judge(reranked: RerankResult, fused: Sequence[Candidate], config: GateSettings) -> Verdict:
    """`reranked` is the rerank step's result; `fused` every fused candidate (the vector arm's best
    similarity may sit outside the top_k)."""
    if not fused:
        return Verdict(False, "none", None, None, LOW_RELEVANCE)
    if not reranked.skipped and reranked.scores:
        best = max(reranked.scores.values())
        return _compare("rerank", best, config.rerank_threshold)
    similarities = [c.similarity for c in fused if c.similarity is not None]
    if similarities:
        return _compare("vector", max(similarities), config.vector_threshold)
    return Verdict(True, "none", None, None, flags=("answerability_unknown",))


def _compare(basis: Literal["rerank", "vector"], best: float, threshold: float) -> Verdict:
    if best >= threshold:
        return Verdict(True, basis, best, threshold)
    return Verdict(False, basis, best, threshold, LOW_RELEVANCE)


@dataclass(frozen=True)
class Suggestion:
    title: str
    document_public_id: str
    url: str | None


@dataclass(frozen=True)
class Refusal:
    """Plain text parts; the client renders them as text, never as markup."""

    message: str
    contact_heading: str | None = None
    contact_info: str | None = None
    suggestions_heading: str | None = None
    suggestions: list[Suggestion] = field(default_factory=list)


def refusal(candidates: Sequence[Candidate], contact_info: str, lang: Lang) -> Refusal:
    """The refusal text, the bot's contact info when it has one, and the two closest documents
    (best first, one entry per document). Every part comes from the bot's own rows, none from
    the question or a model."""
    suggestions: list[Suggestion] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate.document_public_id in seen or not candidate.document_title.strip():
            continue
        seen.add(candidate.document_public_id)
        suggestions.append(Suggestion(candidate.document_title, candidate.document_public_id, candidate.external_url))
        if len(suggestions) == MAX_SUGGESTIONS:
            break
    contact = contact_info.strip()
    return Refusal(
        message=answer_text("refusal_low_relevance", lang),
        contact_heading=answer_text("refusal_contact", lang) if contact else None,
        contact_info=contact or None,
        suggestions_heading=answer_text("refusal_suggestions", lang) if suggestions else None,
        suggestions=suggestions,
    )
