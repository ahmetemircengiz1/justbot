"""Answerability gate and the helpful refusal (RAG-050, RAG-051).

Before any LLM call: if the best rerank score is below `tau_answerable` (or, when the reranker was
skipped, the best vector similarity is below `tau_vec`), the question is refused without the LLM,
`refusal_reason = low_relevance`. The refusal always helps: the bot's contact info (when set) and
the titles of the two closest documents.

When neither score exists (no reranker answer and no vector similarity: embedding down or over
its budget, reranker off or down), relevance cannot be judged, so the LLM is not called either:
the answer is search-only mode (Spec 03 section 13), `refusal_reason = search_only`. Letting
it through would let anyone who exhausts the embedding budget switch RAG-050 off.

A bot may only raise a threshold above the platform value; lowering one is a platform change
with a decision record (EVL-020).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import ipaddress
import math
import unicodedata
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from typing import Any, Literal

from app.i18n.messages import Lang, answer_text
from app.services.rag.rerank import RerankResult
from app.services.rag.retrieval import Candidate

LOW_RELEVANCE = "low_relevance"
SEARCH_ONLY = "search_only"  # no score to judge by: answered in search-only mode
REASONS = (LOW_RELEVANCE, SEARCH_ONLY)  # both in models.chat.REFUSAL_REASONS
MAX_SUGGESTIONS = 2  # low_relevance: the two closest documents (RAG-051)
MAX_SEARCH_ONLY = 3  # search_only: the best three chunks with an excerpt (Spec 03 section 13)
EXCERPT_CHARS = 240


@dataclass(frozen=True)
class GateSettings:
    rerank_threshold: float = 0.1
    vector_threshold: float = 0.6


def gate_settings(settings, bot_settings: Mapping[str, Any] | None = None) -> GateSettings:
    """Platform values from the config. A bot's own `answerable_rerank_threshold` /
    `answerable_vector_threshold` win only when stricter (platform value..1, ARC-042); anything
    else in the bot row is ignored."""
    bot = bot_settings or {}
    return GateSettings(
        rerank_threshold=_stricter(bot.get("answerable_rerank_threshold"), settings.answerable_rerank_threshold),
        vector_threshold=_stricter(bot.get("answerable_vector_threshold"), settings.answerable_vector_threshold),
    )


def _stricter(value: Any, platform: float) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool) and platform <= value <= 1.0:
        return float(value)
    return platform


@dataclass(frozen=True)
class Verdict:
    answerable: bool
    basis: Literal["rerank", "vector", "none"]
    best: float | None  # the score that was compared, for the trace
    threshold: float | None
    reason: str | None = None  # refusal_reason when not answerable
    flags: tuple[str, ...] = ()


def judge(reranked: RerankResult, config: GateSettings) -> Verdict:
    """Judged on what the LLM would see: `reranked.candidates`, the top_k. A close chunk that did
    not make the context must not let the LLM answer from the ones that did."""
    chosen = reranked.candidates
    if not chosen:
        return Verdict(False, "none", None, None, LOW_RELEVANCE)
    scores = [reranked.scores[c.chunk_id] for c in chosen if c.chunk_id in reranked.scores]
    if not reranked.skipped and scores:
        return _compare("rerank", max(scores), config.rerank_threshold)
    # A zero-norm vector has NaN similarity in pgvector: only real numbers are compared.
    similarities = [c.similarity for c in chosen if c.similarity is not None and math.isfinite(c.similarity)]
    if similarities:
        return _compare("vector", max(similarities), config.vector_threshold)
    return Verdict(False, "none", None, None, SEARCH_ONLY, flags=("answerability_unknown",))


def _compare(basis: Literal["rerank", "vector"], best: float, threshold: float) -> Verdict:
    if best >= threshold:
        return Verdict(True, basis, best, threshold)
    return Verdict(False, basis, best, threshold, LOW_RELEVANCE)


@dataclass(frozen=True)
class Suggestion:
    title: str
    document_public_id: str
    url: str | None  # http(s) only, else None
    excerpt: str | None = None  # search-only mode


@dataclass(frozen=True)
class Refusal:
    """Plain text parts; the client renders them as text, never as markup."""

    message: str
    contact_heading: str | None = None
    contact_info: str | None = None
    suggestions_heading: str | None = None
    suggestions: list[Suggestion] = field(default_factory=list)


# A refusal after the model answered (grounding check, provider safety stop) says the answer could
# not be trusted; the others say the sources hold no answer.
_MESSAGES = {SEARCH_ONLY: "search_only", "grounding_failed": "refusal_grounding", "output_guard": "refusal_grounding"}


def refusal(candidates: Sequence[Candidate], contact_info: str, lang: Lang, reason: str = LOW_RELEVANCE) -> Refusal:
    """The answer without the LLM, best candidates first. Every part comes from the bot's own rows,
    none from the question or a model.

    - `low_relevance` (RAG-051): the refusal text, the bot's contact info when it has one, and the
      two closest documents, one entry per document.
    - `search_only` (Spec 03 section 13): "cannot answer right now;
      related sources:" and the best three chunks with their document title and an excerpt.
    """
    search_only = reason == SEARCH_ONLY
    suggestions: list[Suggestion] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate.document_title.strip() or (not search_only and candidate.document_public_id in seen):
            continue
        seen.add(candidate.document_public_id)
        excerpt = _excerpt(candidate.text) if search_only else None
        suggestions.append(
            Suggestion(candidate.document_title, candidate.document_public_id, safe_url(candidate.external_url), excerpt)
        )
        if len(suggestions) == (MAX_SEARCH_ONLY if search_only else MAX_SUGGESTIONS):
            break
    contact = contact_info.strip()
    return Refusal(
        message=answer_text(_MESSAGES.get(reason, "refusal_low_relevance"), lang),
        contact_heading=answer_text("refusal_contact", lang) if contact else None,
        contact_info=contact or None,
        suggestions_heading=answer_text("refusal_suggestions", lang) if suggestions and not search_only else None,
        suggestions=suggestions,
    )


def safe_url(url: str | None) -> str | None:
    """Only an absolute http(s) link with a host is passed on; `javascript:`, `data:` and anything
    unparsable become None, whatever the row holds."""
    url = (url or "").strip()
    # urlsplit drops tabs and newlines before parsing: refuse them, so what was checked is
    # exactly what is passed on.
    # Format characters (bidi overrides, zero-width) make a link read differently from where it goes.
    if not url or any(c.isspace() or ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F or unicodedata.category(c) == "Cf" for c in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:  # urlsplit lowercases the scheme
        return None
    # "https://uni.edu.tr@phish.example/" shows one host and opens another; a non-ASCII host can
    # imitate a known one (punycode `xn--` stays visible as such).
    if "@" in parts.netloc or not parts.hostname.isascii():
        return None
    # Browsers read "\\" as "/" in http(s) URLs, urlsplit does not: the host it checked would not be
    # the host opened. A percent-escape in the host is refused for the same reason.
    if "\\" in url or "%" in parts.netloc:
        return None
    # A public answer links to public sites: no IP literal, no single-label or local host.
    host = parts.hostname.rstrip(".")  # "localhost." and "intranet." are the same hosts
    if host == "localhost" or host.endswith(".localhost") or "." not in host or _is_ip(host):
        return None
    return url


def _is_ip(host: str) -> bool:
    """An IP literal, or what a browser would parse as IPv4 (WHATWG): a host whose last label is
    a number, decimal or hex ("127.1", "0x7f.0.0.1", "2130706433"). A real TLD is never numeric."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        last = host.rstrip(".").rsplit(".", 1)[-1]
        return last.isdigit() or last.startswith("0x")
    return True


def _excerpt(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= EXCERPT_CHARS:
        return flat
    cut = flat[:EXCERPT_CHARS].rsplit(" ", 1)[0] or flat[:EXCERPT_CHARS]
    return cut + "…"
