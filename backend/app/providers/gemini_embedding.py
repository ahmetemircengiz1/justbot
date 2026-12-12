"""Gemini embedding adapter (ING-050, SEC-080).

One `batchEmbedContents` call per batch through the shared outbound client:
https only, allowlisted host, no redirects, capped response. The key travels in
the `x-goog-api-key` header, never in the URL, and never appears in a log line,
an error or its detail. Every vector is checked (count, length, finite values),
cut to `dim` components and L2-normalized here (Matryoshka truncation needs the
re-normalization), so callers only ever see unit vectors of the right size.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable, Sequence

import httpx

from app.providers.base import ProviderError, ProviderErrorKind, check_model_id
from app.providers.embedding import EMBEDDING_DIM, EmbeddingProvider, EmbeddingTask, Vector, reduce_dimension
from app.services.http import OutboundBlocked, ResponseTooLarge, read_capped

logger = logging.getLogger(__name__)

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_BATCH = 100  # OPEN: the documented limit is not stated; 100 is the commonly enforced one
MAX_RESPONSE_BYTES = 8 * 1024 * 1024  # 100 vectors of 768 floats are about 2 MB of JSON
MAX_RETRY_AFTER_S = 300.0
_MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,79}")


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after", "")
    if raw.isascii() and raw.isdigit():
        return min(float(raw), MAX_RETRY_AFTER_S)
    return None


def _kind_for(status: int) -> ProviderErrorKind:
    if status == 429:
        return ProviderErrorKind.RATE_LIMITED
    if status in (401, 403):
        return ProviderErrorKind.AUTH
    if status in (408, 504):
        return ProviderErrorKind.TIMEOUT
    if status >= 500:
        return ProviderErrorKind.UNAVAILABLE
    return ProviderErrorKind.BAD_REQUEST


class GeminiEmbedding(EmbeddingProvider):
    name = "gemini-embedding"

    def __init__(
        self,
        api_key: str,
        model_id: str,
        client: Callable[[], httpx.AsyncClient],
        *,
        dim: int = EMBEDDING_DIM,
        max_batch: int = MAX_BATCH,
    ) -> None:
        if not api_key:
            raise ValueError("the embedding adapter needs an API key")
        check_model_id(model_id)
        if not _MODEL_ID.fullmatch(model_id):
            raise ValueError("model id has characters that cannot stand in a URL path")
        if not 1 <= max_batch <= MAX_BATCH:
            raise ValueError("batch size out of range")
        self._key = api_key
        self._client = client
        self.model_id = model_id
        self.dim = dim
        self.max_batch = max_batch

    def __repr__(self) -> str:  # the key never shows up in a repr, a log or a traceback
        return f"GeminiEmbedding(model_id={self.model_id!r}, dim={self.dim})"

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[Vector]:
        if not texts:
            return []
        if len(texts) > self.max_batch:
            raise ProviderError(ProviderErrorKind.BAD_REQUEST, self.name, "batch too large")
        model = f"models/{self.model_id}"
        body = {
            "requests": [
                {
                    "model": model,
                    "content": {"parts": [{"text": text}]},
                    "taskType": task.value,
                    "outputDimensionality": self.dim,
                }
                for text in texts
            ]
        }
        url = f"{API_BASE}/{model}:batchEmbedContents"
        headers = {"x-goog-api-key": self._key, "content-type": "application/json"}
        client = self._client()
        try:
            request = client.build_request("POST", url, headers=headers, content=json.dumps(body))
            response = await client.send(request, stream=True)
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "timeout") from None
        except OutboundBlocked:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "outbound blocked") from None
        except httpx.HTTPError as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from None
        try:
            raw = await read_capped(response, MAX_RESPONSE_BYTES)
        except ResponseTooLarge:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "response too large") from None
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "timeout") from None
        except httpx.HTTPError as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from None
        finally:
            await response.aclose()
        if response.status_code != 200:
            kind = _kind_for(response.status_code)
            logger.warning("embedding_call_failed provider=%s status=%d kind=%s", self.name, response.status_code, kind.value)
            raise ProviderError(kind, self.name, f"status {response.status_code}", retry_after_s=_retry_after(response))
        return self._vectors(raw, len(texts))

    def _vectors(self, raw: bytes, expected: int) -> list[Vector]:
        try:
            payload = json.loads(raw)
            items = payload["embeddings"]
            if not isinstance(items, list) or len(items) != expected:
                raise ValueError("count")
            vectors: list[Vector] = []
            for item in items:
                values = item["values"]
                if not isinstance(values, list) or not all(
                    isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) for v in values
                ):
                    raise ValueError("values")
                vectors.append(reduce_dimension([float(v) for v in values], self.dim))
            return vectors
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            # OverflowError: an integer too large for a float; RecursionError: deeply nested JSON.
            # A malformed answer is the provider's fault; the call may be retried.
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "malformed response") from None
