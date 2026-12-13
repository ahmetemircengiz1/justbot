"""Reranker port over HTTP to the internal reranker service (RAG-040, ARC-001).

The service scores (question, passage) pairs with `BAAI/bge-reranker-v2-m3` (int8, CPU). Every
call carries the shared secret; answers are checked before they are trusted: one finite score
in 0..1 per passage, or the call failed.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import httpx

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.reranker import RerankCandidate, Reranker, RerankScore
from app.services.http import OutboundBlocked, ResponseTooLarge, build_internal_client

MODEL_NAME = "bge-reranker-v2-m3@int8"

_STATUS_KINDS = {
    401: ProviderErrorKind.AUTH,
    400: ProviderErrorKind.BAD_REQUEST,
    504: ProviderErrorKind.TIMEOUT,  # the service stopped scoring at our budget
    413: ProviderErrorKind.BAD_REQUEST,
    503: ProviderErrorKind.RATE_LIMITED,  # busy: one request at a time, never queued
}


MAX_RESPONSE_BYTES = 16 * 1024  # 32 scores as JSON fit many times over


def build_http_reranker(settings, transport: httpx.AsyncBaseTransport | None = None) -> HttpReranker | None:
    """The reranker from config, or None when RERANKER_URL is empty (fusion order is used).

    The client's own timeout is the rerank budget: a late answer is useless, so the connection is
    not kept waiting after `rerank()` has given up on it.
    """
    if not settings.reranker_url:
        return None
    client = build_internal_client(
        settings.reranker_url, settings.rerank_timeout_ms / 1000, MAX_RESPONSE_BYTES, transport=transport
    )
    return HttpReranker(client, settings.reranker_secret.get_secret_value(), budget_ms=settings.rerank_timeout_ms)


class HttpReranker(Reranker):
    name = MODEL_NAME

    def __init__(self, client: httpx.AsyncClient, secret: str, *, budget_ms: int | None = None) -> None:
        self._client = client
        # Sent with every call: the service stops scoring once we have stopped waiting, so a late
        # question does not keep the model from the next one (it serves one at a time).
        self._budget_ms = budget_ms
        self._headers = {"Authorization": f"Bearer {secret}"}

    async def aclose(self) -> None:
        await self._client.aclose()

    async def rerank(self, query: str, candidates: Sequence[RerankCandidate]) -> list[RerankScore]:
        if not candidates:
            return []
        try:
            body: dict = {"query": query, "passages": [c.text for c in candidates]}
            if self._budget_ms is not None:
                body["budget_ms"] = self._budget_ms
            response = await self._client.post("/rerank", json=body, headers=self._headers)
        except httpx.TimeoutException as error:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, type(error).__name__) from error
        except (httpx.HTTPError, ResponseTooLarge, OutboundBlocked) as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from error
        if response.status_code != 200:
            kind = _STATUS_KINDS.get(response.status_code, ProviderErrorKind.UNAVAILABLE)
            raise ProviderError(kind, self.name, f"status {response.status_code}")
        scores = _scores(response, len(candidates))
        order = sorted(range(len(candidates)), key=lambda i: (-scores[i], i))
        return [RerankScore(candidates[i].id, scores[i]) for i in order]


def _scores(response: httpx.Response, expected: int) -> list[float]:
    try:
        data = response.json()
    except ValueError as error:
        raise ProviderError(ProviderErrorKind.UNAVAILABLE, MODEL_NAME, "invalid json") from error
    scores = data.get("scores") if isinstance(data, dict) else None
    if (
        not isinstance(scores, list)
        or len(scores) != expected
        # Range before isfinite: a huge JSON integer is out of range, not an OverflowError.
        or not all(isinstance(s, int | float) and not isinstance(s, bool) and 0 <= s <= 1 and math.isfinite(s) for s in scores)
    ):
        raise ProviderError(ProviderErrorKind.UNAVAILABLE, MODEL_NAME, "invalid scores")
    return [float(s) for s in scores]
