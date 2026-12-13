# covers: CON-031, RAG-040, RAG-041
"""Properties: whatever the reranker service answers, the adapter returns one score in 0..1 per
candidate, highest first, or raises ProviderError; and rerank never fails the question."""

from __future__ import annotations

import json

import httpx
from hypothesis import given
from hypothesis import strategies as st

from app.providers.base import ProviderError
from app.providers.http_reranker import HttpReranker
from app.providers.reranker import RerankCandidate, Reranker, RerankScore
from app.services.http import build_internal_client
from app.services.rag.query import prepare_query
from app.services.rag.rerank import rerank
from tests.test_rerank import FUSED

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.integers(min_value=10**300) | st.floats() | st.text(max_size=10),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.sampled_from(["scores", "x"]), inner, max_size=2),
    max_leaves=12,
)
bodies = (
    st.binary(max_size=200)
    | json_values.map(lambda v: json.dumps(v, allow_nan=True).encode())
    | st.lists(st.floats(allow_nan=True, allow_infinity=True), max_size=4).map(lambda s: json.dumps({"scores": s}).encode())
    | st.integers(0, 3).map(lambda n: json.dumps({"scores": [0.5] * 3, "pad": "x" * (n * 30_000)}).encode())
)
CANDIDATES = [RerankCandidate(c, c.upper()) for c in "abc"]


@given(st.sampled_from([200, 200, 200, 400, 401, 500, 503]), bodies)
async def test_any_answer_is_valid_scores_or_a_provider_error(status, body) -> None:
    client = build_internal_client(
        "http://reranker:8800", 1.0, 64_000, transport=httpx.MockTransport(lambda r: httpx.Response(status, content=body))
    )
    try:
        scored = await HttpReranker(client, "s" * 40).rerank("q", CANDIDATES)
    except ProviderError:
        return
    assert status == 200 and sorted(s.id for s in scored) == ["a", "b", "c"]
    values = [s.score for s in scored]
    assert all(0 <= v <= 1 for v in values) and values == sorted(values, reverse=True)


@given(st.lists(st.tuples(st.integers(0, 25), st.floats(allow_nan=True)), max_size=25), st.integers(4, 10))
async def test_rerank_returns_top_k_known_candidates_whatever_the_port_answers(answer, top_k) -> None:
    class Arbitrary(Reranker):
        name = "arbitrary"

        async def rerank(self, query, candidates):
            ids = [c.id for c in candidates]
            return [RerankScore(ids[i] if i < len(ids) else "unknown", s) for i, s in answer]

    result = await rerank(Arbitrary(), prepare_query("soru"), FUSED, top_k=top_k, timeout_ms=400)
    known = {c.chunk_id for c in FUSED}
    assert len(result.candidates) == top_k and {c.chunk_id for c in result.candidates} <= known
    assert len({c.chunk_id for c in result.candidates}) == top_k
    if result.skipped:
        assert result.candidates == FUSED[:top_k]
    else:
        assert all(s == s for s in result.scores.values())  # no NaN ever ranks a passage
