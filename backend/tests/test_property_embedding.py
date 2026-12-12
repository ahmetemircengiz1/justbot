# covers: ING-050, ING-051
"""Properties: any provider answer yields unit vectors or a ProviderError; batching keeps every
text once, in order, within the limits."""

from __future__ import annotations

import hashlib
import json
import math

import httpx
from hypothesis import given
from hypothesis import strategies as st

from app.providers.base import ProviderError
from app.providers.embedding import EMBEDDING_DIM, EmbeddingTask
from app.providers.gemini_embedding import GeminiEmbedding
from app.services.content.chunking import count_tokens
from app.services.content.embedding import EmbedItem, _batches
from app.services.http import build_client

json_values = st.recursive(
    st.none() | st.booleans() | st.floats(allow_nan=True) | st.integers() | st.text(max_size=5),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.sampled_from(["embeddings", "values", "x"]), inner, max_size=3),
    max_leaves=12,
)
vectors = st.lists(st.floats(allow_nan=False, allow_infinity=False, width=32), min_size=EMBEDDING_DIM, max_size=EMBEDDING_DIM + 4)
answers = (
    json_values.map(lambda v: json.dumps(v).encode())
    | st.binary(max_size=40)
    | st.lists(vectors, min_size=0, max_size=3).map(lambda vs: json.dumps({"embeddings": [{"values": v} for v in vs]}).encode())
)


@given(answer=answers, count=st.integers(1, 3))
async def test_any_answer_gives_unit_vectors_or_a_provider_error(answer: bytes, count: int) -> None:
    client = build_client(
        ["generativelanguage.googleapis.com"], 5, 1 << 20, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=answer))
    )
    adapter = GeminiEmbedding("k", "gemini-embedding-001", lambda: client)
    async with client:
        try:
            result = await adapter.embed(["t"] * count, EmbeddingTask.DOCUMENT)
        except ProviderError:
            return
    assert len(result) == count
    for vector in result:
        assert len(vector) == EMBEDDING_DIM
        assert math.isclose(math.fsum(v * v for v in vector), 1.0, abs_tol=1e-9)


@given(
    texts=st.lists(st.text(max_size=60), max_size=30),
    max_items=st.integers(1, 8),
    max_tokens=st.integers(1, 40),
)
def test_batches_keep_every_text_once_in_order_within_limits(texts: list[str], max_items: int, max_tokens: int) -> None:
    items = [EmbedItem(hashlib.sha256(f"{i}".encode()).hexdigest(), t) for i, t in enumerate(texts)]
    batches = _batches(items, max_items, max_tokens)
    assert [item for batch in batches for item, _ in batch] == items
    for batch in batches:
        assert 1 <= len(batch) <= max_items
        costs = [cost for _, cost in batch]
        assert all(cost == max(1, count_tokens(item.text)) for item, cost in batch)
        assert len(batch) == 1 or sum(costs) <= max_tokens
