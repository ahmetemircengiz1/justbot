# covers: CON-031, RAG-050, RAG-051
"""Properties: the gate refuses exactly when the deciding score is below its threshold, and the
refusal lists at most two distinct documents, all taken from the candidates."""

from __future__ import annotations

import dataclasses

from hypothesis import given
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
    verdict = judge(RerankResult(candidates=fused[:6], scores=scores, skipped=skipped), fused, config)
    similarities = [c.similarity for c in fused if c.similarity is not None]
    if not fused:
        assert not verdict.answerable
    elif scores:
        assert verdict.basis == "rerank" and verdict.answerable == (max(scores.values()) >= rerank_threshold)
    elif similarities:
        assert verdict.basis == "vector" and verdict.answerable == (max(similarities) >= vector_threshold)
    else:
        assert verdict.answerable and verdict.flags == ("answerability_unknown",)
    assert verdict.answerable == (verdict.reason is None)

    answer = refusal(fused, "", "tr")
    ids = [s.document_public_id for s in answer.suggestions]
    assert len(ids) == len(set(ids)) <= 2
    titled = [c for c in fused if c.document_title.strip()]
    expected = list(dict.fromkeys(c.document_public_id for c in titled))[:2]
    assert ids == expected
