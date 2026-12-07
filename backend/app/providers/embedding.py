"""Embedding port (ING-050): task-typed, 768-dim, L2-normalized vectors."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Sequence
from enum import StrEnum

EMBEDDING_DIM = 768

Vector = tuple[float, ...]


class EmbeddingTask(StrEnum):
    DOCUMENT = "RETRIEVAL_DOCUMENT"
    QUERY = "RETRIEVAL_QUERY"


def l2_normalize(values: Sequence[float]) -> Vector:
    """Unit-length copy. Scales by the largest magnitude first so tiny or huge values neither underflow nor overflow."""
    if not all(math.isfinite(v) for v in values):
        raise ValueError("cannot normalize a vector with NaN or infinite components")
    peak = max((abs(v) for v in values), default=0.0)
    if peak == 0.0:
        raise ValueError("cannot normalize a zero or non-finite vector")
    scaled = [v / peak for v in values]
    norm = math.sqrt(math.fsum(v * v for v in scaled))
    return tuple(v / norm for v in scaled)


def reduce_dimension(values: Sequence[float], dim: int = EMBEDDING_DIM) -> Vector:
    """Matryoshka truncation: keep the first `dim` components, then re-normalize (required after truncation)."""
    if len(values) < dim:
        raise ValueError(f"vector has {len(values)} components, need at least {dim}")
    return l2_normalize(values[:dim])


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine of two already-normalized vectors."""
    return math.fsum(x * y for x, y in zip(a, b, strict=True))


class EmbeddingProvider(ABC):
    name: str
    model_id: str
    dim: int = EMBEDDING_DIM
    max_batch: int = 100

    @abstractmethod
    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[Vector]:
        """One normalized `dim`-length vector per text, same order. Raise ProviderError on failure."""
