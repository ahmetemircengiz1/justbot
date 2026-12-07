# covers: ING-050, ARC-001, CON-031
"""Property tests for provider helpers that process arbitrary text."""

from __future__ import annotations

import math

from hypothesis import example, given
from hypothesis import strategies as st

from app.providers.base import check_model_id
from app.providers.embedding import EMBEDDING_DIM, l2_normalize
from app.providers.fakes import FakeEmbedding, FakeReranker, fold
from app.providers.reranker import RerankCandidate

_emb = FakeEmbedding()


@given(st.text(max_size=300))
def test_fake_vector_always_normalized_for_any_text(text: str) -> None:
    vec = _emb.vector(text)
    assert len(vec) == EMBEDDING_DIM
    assert math.isclose(math.fsum(x * x for x in vec), 1.0, rel_tol=1e-9)


@given(st.text(max_size=200))
@example("𝕊")  # styled capital: decomposed after lowercasing before the fix
@example("İSTANBUL ışık")
def test_fold_is_idempotent(text: str) -> None:
    assert fold(fold(text)) == fold(text)


@given(st.lists(st.floats(), min_size=1, max_size=50))
@example([8.671050098613742e-231])  # squares underflowed to zero before the fix
@example([1e300, 1e300])  # squares overflow without scaling
@example([1.0, float("nan")])  # NaN after the first element slipped past max()
def test_normalize_unit_length_or_value_error(values: list[float]) -> None:
    try:
        out = l2_normalize(values)
    except ValueError:
        assert all(v == 0 for v in values) or not all(math.isfinite(v) for v in values)
        return
    assert math.isclose(math.fsum(x * x for x in out), 1.0, rel_tol=1e-9)


@given(st.text(max_size=60))
def test_check_model_id_only_raises_value_error(value: str) -> None:
    try:
        check_model_id(value)
    except ValueError:
        pass


@given(st.text(max_size=80), st.lists(st.text(max_size=80), max_size=8))
async def test_reranker_returns_every_candidate_once(query: str, texts: list[str]) -> None:
    cands = [RerankCandidate(f"c{i}", t) for i, t in enumerate(texts)]
    scores = await FakeReranker().rerank(query, cands)
    assert sorted(s.id for s in scores) == sorted(c.id for c in cands)
    assert all(0.0 <= s.score <= 1.0 for s in scores)
    assert [s.score for s in scores] == sorted((s.score for s in scores), reverse=True)
