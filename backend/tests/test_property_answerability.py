# covers: CON-031, RAG-050, RAG-051
"""Properties: the gate refuses exactly when the deciding score is below its threshold, and the
refusal lists at most two distinct documents, all taken from the candidates."""

from __future__ import annotations

import dataclasses
import unicodedata

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.rag.answerability import GateSettings, judge, refusal
from app.services.rag.rerank import RerankResult
from tests.test_rerank import candidate

unit = st.floats(0, 1)
maybe_unit = st.none() | unit


@given(st.lists(st.tuples(maybe_unit, unit, st.integers(0, 4), st.text(max_size=8)), max_size=12),
       st.booleans(), unit, unit)
def test_the_gate_and_the_refusal(rows, skipped, rerank_threshold, vector_threshold) -> None:
    fused = [
        dataclasses.replace(candidate(i, "t"), similarity=sim, document_public_id=f"doc_{doc}", document_title=title)
        for i, (sim, _, doc, title) in enumerate(rows)
    ]
    scores = {} if skipped else {c.chunk_id: s for c, (_, s, _, _) in zip(fused, rows, strict=True)}
    config = GateSettings(rerank_threshold, vector_threshold)
    chosen = fused[:6]
    verdict = judge(RerankResult(candidates=chosen, scores=scores, skipped=skipped), config)
    similarities = [c.similarity for c in chosen if c.similarity is not None]
    if not chosen:
        assert not verdict.answerable
    elif scores:
        best = max(scores[c.chunk_id] for c in chosen)
        assert verdict.basis == "rerank" and verdict.answerable == (best >= rerank_threshold)
    elif similarities:
        assert verdict.basis == "vector" and verdict.answerable == (max(similarities) >= vector_threshold)
    else:
        assert not verdict.answerable and verdict.reason == "search_only"
    assert verdict.answerable == (verdict.reason is None)

    unknown = refusal(fused, "", "tr", reason="search_only")
    assert len(unknown.suggestions) <= 3 and all(s.excerpt is not None for s in unknown.suggestions)
    answer = refusal(fused, "", "tr")
    ids = [s.document_public_id for s in answer.suggestions]
    assert len(ids) == len(set(ids)) <= 2
    titled = [c for c in fused if c.document_title.strip()]
    expected = list(dict.fromkeys(c.document_public_id for c in titled))[:2]
    assert ids == expected


@example("HTTP://0")
@example("http://localhost./")
@example("https://x.edu.tr/\u202efdp.exe")
@example("https://a.edu.tr@b.example/")
@example("HTTP://\u16800")
@example("https://x.edu.tr/a\nb")
@given(st.one_of(st.none(), st.text(max_size=40), st.sampled_from(["javascript:", "data:", "http://", "https://", "vbscript:", "https://x.edu.tr@", "http://localhost.", "http://a."]).flatmap(
    lambda scheme: st.text(max_size=20).map(lambda rest: scheme + rest))))
def test_safe_url_passes_only_http_links(url) -> None:
    from urllib.parse import urlsplit

    from app.services.rag.answerability import safe_url

    kept = safe_url(url)
    assert kept is None or (urlsplit(kept).scheme in ("http", "https") and urlsplit(kept).hostname)
    assert kept is None or ("@" not in urlsplit(kept).netloc and urlsplit(kept).hostname.isascii())
    host = urlsplit(kept).hostname.rstrip(".") if kept else ""
    assert kept is None or ("." in host and host != "localhost" and not host.endswith(".localhost"))
    # Nothing urlsplit would silently drop: what was checked is what is passed on.
    assert kept is None or not any(
        c.isspace() or ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F or unicodedata.category(c) == "Cf" for c in kept
    )
