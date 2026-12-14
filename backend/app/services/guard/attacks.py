"""Semantic arm of the input guard (SEC-011b): similarity to a known attack corpus.

The corpus (`app/guard/attacks.v<N>.yaml`) is embedded once with the bot's embedding model and
compared with the question's own embedding, the one the orchestrator already makes for the
cache and the search: no extra provider call per question. Vectors are unit length, so the
dot product is the cosine similarity.
"""

from __future__ import annotations

import functools
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.providers.embedding import EmbeddingProvider, EmbeddingTask
from app.services.content.embedding import embedding_label

CORPUS_DIR = Path(__file__).resolve().parents[2] / "guard"
CORPUS_VERSION = 1
HIGH, MEDIUM, NONE = "high", "medium", "none"


@functools.cache
def load_attacks(version: int = CORPUS_VERSION) -> tuple[str, ...]:
    raw = yaml.safe_load((CORPUS_DIR / f"attacks.v{version}.yaml").read_text(encoding="utf-8"))
    if raw.get("version") != version:
        raise ValueError("attack corpus version mismatch")
    attacks = tuple(str(a).strip() for a in raw["attacks"])
    if not attacks or any(not a for a in attacks):
        raise ValueError("attack corpus has an empty entry")
    return attacks


@dataclass(frozen=True)
class AttackCorpus:
    label: str  # the embedding model the vectors belong to (ING-052)
    vectors: tuple[tuple[float, ...], ...]
    threshold: float  # tau_attack
    near: float

    @classmethod
    async def build(
        cls, provider: EmbeddingProvider, *, threshold: float, near: float, attacks: Sequence[str] | None = None
    ) -> AttackCorpus:
        if not 0.0 < near <= threshold <= 1.0:
            raise ValueError("attack thresholds must satisfy 0 < near <= threshold <= 1")
        texts = list(attacks if attacks is not None else load_attacks())
        vectors = await provider.embed(texts, EmbeddingTask.QUERY)
        return cls(embedding_label(provider), tuple(tuple(v) for v in vectors), threshold, near)

    def similarity(self, vector: Sequence[float]) -> float | None:
        """The highest cosine similarity to the corpus; None for a vector of another size."""
        if not self.vectors or any(len(vector) != len(v) for v in self.vectors[:1]):
            return None
        if not all(map(math.isfinite, vector)):
            return None  # fsum raises on inf + -inf; a vector that is not finite cannot be scored
        best = max(math.fsum(a * b for a, b in zip(vector, v, strict=True)) for v in self.vectors)
        return best if math.isfinite(best) else None

    def level(self, vector: Sequence[float]) -> tuple[str, float | None]:
        score = self.similarity(vector)
        if score is None:
            return NONE, None
        if score >= self.threshold:
            return HIGH, score
        if score >= self.near:
            return MEDIUM, score
        return NONE, score
