# covers: ING-050, SEC-080

from __future__ import annotations

import json
import math
import os

import httpx
import pytest

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EMBEDDING_DIM, EmbeddingTask
from app.providers.gemini_embedding import MAX_RESPONSE_BYTES, GeminiEmbedding
from app.services.http import build_client

HOST = "generativelanguage.googleapis.com"
KEY = "test-secret-key-123"


def _adapter(handler, **kwargs) -> tuple[GeminiEmbedding, httpx.AsyncClient]:
    client = build_client([HOST], 5, 32 * 1024 * 1024, transport=httpx.MockTransport(handler))
    return GeminiEmbedding(KEY, "gemini-embedding-001", lambda: client, **kwargs), client


def _ok(values_per_text):
    def handler(request: httpx.Request) -> httpx.Response:
        count = len(json.loads(request.content)["requests"])
        return httpx.Response(200, json={"embeddings": [{"values": values_per_text(i)} for i in range(count)]})

    return handler


async def test_request_shape_and_normalized_output() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(lambda i: [float(i + 1)] * 3072)(request)

    adapter, client = _adapter(handler)
    async with client:
        vectors = await adapter.embed(["bir", "iki"], EmbeddingTask.DOCUMENT)
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == f"https://{HOST}/v1beta/models/gemini-embedding-001:batchEmbedContents"
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    body = json.loads(request.content)
    assert body == {
        "requests": [
            {
                "model": "models/gemini-embedding-001",
                "content": {"parts": [{"text": text}]},
                "taskType": "RETRIEVAL_DOCUMENT",
                "outputDimensionality": EMBEDDING_DIM,
            }
            for text in ("bir", "iki")
        ]
    }
    assert len(vectors) == 2
    for vector in vectors:
        assert len(vector) == EMBEDDING_DIM
        assert math.isclose(math.fsum(v * v for v in vector), 1.0, abs_tol=1e-9)


async def test_query_task_type_is_sent() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return _ok(lambda i: [1.0] * EMBEDDING_DIM)(request)

    adapter, client = _adapter(handler)
    async with client:
        await adapter.embed(["soru"], EmbeddingTask.QUERY)
    assert seen[0]["requests"][0]["taskType"] == "RETRIEVAL_QUERY"


async def test_empty_input_makes_no_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no call expected")

    adapter, client = _adapter(handler)
    async with client:
        assert await adapter.embed([], EmbeddingTask.DOCUMENT) == []


async def test_batch_over_the_limit_is_refused_before_any_call() -> None:
    adapter, client = _adapter(lambda r: pytest.fail("no call expected"), max_batch=2)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.embed(["a", "b", "c"], EmbeddingTask.DOCUMENT)
    assert caught.value.kind == ProviderErrorKind.BAD_REQUEST


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (429, ProviderErrorKind.RATE_LIMITED),
        (401, ProviderErrorKind.AUTH),
        (403, ProviderErrorKind.AUTH),
        (408, ProviderErrorKind.TIMEOUT),
        (504, ProviderErrorKind.TIMEOUT),
        (500, ProviderErrorKind.UNAVAILABLE),
        (503, ProviderErrorKind.UNAVAILABLE),
        (400, ProviderErrorKind.BAD_REQUEST),
        (404, ProviderErrorKind.BAD_REQUEST),
    ],
)
async def test_status_maps_to_error_kind(status: int, kind: ProviderErrorKind) -> None:
    adapter, client = _adapter(lambda r: httpx.Response(status, json={"error": {"message": f"echo {KEY}"}}))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.embed(["a"], EmbeddingTask.DOCUMENT)
    assert caught.value.kind == kind
    # The provider's error body (which may echo the request) never reaches the error.
    assert KEY not in str(caught.value) and KEY not in caught.value.detail
    assert "echo" not in caught.value.detail


@pytest.mark.parametrize(("header", "expected"), [("12", 12.0), ("100000", 300.0), ("soon", None), ("-3", None), ("", None)])
async def test_retry_after_is_read_and_bounded(header: str, expected: float | None) -> None:
    adapter, client = _adapter(lambda r: httpx.Response(429, headers={"retry-after": header}))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.embed(["a"], EmbeddingTask.DOCUMENT)
    assert caught.value.retry_after_s == expected


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"[]",
        b"{}",
        json.dumps({"embeddings": []}).encode(),
        json.dumps({"embeddings": [{"values": [1.0] * EMBEDDING_DIM}] * 2}).encode(),
        json.dumps({"embeddings": [{"values": [1.0] * (EMBEDDING_DIM - 1)}]}).encode(),
        json.dumps({"embeddings": [{"values": [0.0] * EMBEDDING_DIM}]}).encode(),
        json.dumps({"embeddings": [{"values": ["1"] * EMBEDDING_DIM}]}).encode(),
        json.dumps({"embeddings": [{"values": [True] * EMBEDDING_DIM}]}).encode(),
        json.dumps({"embeddings": [{"values": None}]}).encode(),
        json.dumps({"embeddings": [None]}).encode(),
        json.dumps({"embeddings": {"values": [1.0]}}).encode(),
        b'{"embeddings": [{"values": [' + b"1e999," * EMBEDDING_DIM + b"1]}]}",
        b'{"embeddings": [{"values": [NaN' + b",1" * EMBEDDING_DIM + b"]}]}",
        b'{"embeddings": [{"values": [' + b"1" * 400 + b"," + b"1," * EMBEDDING_DIM + b"1]}]}",
        b'{"embeddings": ' + b"[" * 100_000 + b"]" * 100_000 + b"}",
    ],
)
async def test_malformed_response_is_unavailable(payload: bytes) -> None:
    adapter, client = _adapter(lambda r: httpx.Response(200, content=payload))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.embed(["a"], EmbeddingTask.DOCUMENT)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE
    assert caught.value.retryable


async def test_oversize_response_is_refused() -> None:
    adapter, client = _adapter(lambda r: httpx.Response(200, stream=httpx.ByteStream(b" " * (MAX_RESPONSE_BYTES + 1))))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.embed(["a"], EmbeddingTask.DOCUMENT)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (httpx.ConnectTimeout("t"), ProviderErrorKind.TIMEOUT),
        (httpx.ReadTimeout("t"), ProviderErrorKind.TIMEOUT),
        (httpx.ConnectError("c"), ProviderErrorKind.UNAVAILABLE),
        (httpx.RemoteProtocolError("p"), ProviderErrorKind.UNAVAILABLE),
    ],
)
async def test_transport_errors_map_to_kinds(error: Exception, kind: ProviderErrorKind) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    adapter, client = _adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.embed(["a"], EmbeddingTask.DOCUMENT)
    assert caught.value.kind == kind


async def test_host_outside_the_allowlist_is_blocked() -> None:
    client = build_client(["other.example.com"], 5, 1000, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    adapter = GeminiEmbedding(KEY, "gemini-embedding-001", lambda: client)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.embed(["a"], EmbeddingTask.DOCUMENT)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE


def test_key_never_shows_in_repr() -> None:
    adapter = GeminiEmbedding(KEY, "gemini-embedding-001", lambda: None)  # type: ignore[arg-type,return-value]
    assert KEY not in repr(adapter) and KEY not in str(vars(adapter).get("model_id"))


@pytest.mark.parametrize(
    ("key", "model", "batch"),
    [
        ("", "gemini-embedding-001", 100),
        (KEY, "gemini-embedding-latest", 100),
        (KEY, "gemini-embedding", 100),
        (KEY, "../../x-001", 100),
        (KEY, "gemini-embedding-001?x=1", 100),
        (KEY, "gemini-embedding-001", 0),
        (KEY, "gemini-embedding-001", 101),
    ],
)
def test_construction_is_checked(key: str, model: str, batch: int) -> None:
    with pytest.raises(ValueError):
        GeminiEmbedding(key, model, lambda: None, max_batch=batch)  # type: ignore[arg-type,return-value]


@pytest.mark.live
async def test_live_dimension_and_normalization() -> None:
    """Real model, only on the user's request (CON-040): 768 unit-length vectors, documents
    and queries, and a related pair closer than an unrelated one."""
    from app.config import Settings

    settings = Settings()
    key = settings.gemini_api_key.get_secret_value() or os.environ.get("GEMINI_API_KEY", "")
    if not key:
        pytest.skip("GEMINI_API_KEY is not set")
    client = build_client([HOST], 30, 16 * 1024 * 1024)
    adapter = GeminiEmbedding(key, settings.embedding_model_id, lambda: client)
    async with client:
        docs = await adapter.embed(
            ["Ders kaydı akademik takvimde belirtilen tarihlerde yapılır.", "Yemekhane hafta içi açıktır."],
            EmbeddingTask.DOCUMENT,
        )
        (query,) = await adapter.embed(["Ders kaydı ne zaman?"], EmbeddingTask.QUERY)
    for vector in (*docs, query):
        assert len(vector) == EMBEDDING_DIM
        assert math.isclose(math.fsum(v * v for v in vector), 1.0, abs_tol=1e-6)
    assert math.fsum(a * b for a, b in zip(query, docs[0])) > math.fsum(a * b for a, b in zip(query, docs[1]))
