"""Reranker port (RAG-040): scores (query, passage) pairs."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class RerankCandidate:
    id: str
    text: str


@dataclass(frozen=True)
class RerankScore:
    id: str
    score: float


class Reranker(ABC):
    name: str

    @abstractmethod
    async def rerank(self, query: str, candidates: Sequence[RerankCandidate]) -> list[RerankScore]:
        """Scores for every candidate, highest first (ties keep input order). Raise ProviderError on failure."""
