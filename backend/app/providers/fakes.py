"""Deterministic fake providers for tests and local development (ARC-001, CON-032).

They never touch the network. Each supports latency and error injection so the
degradation paths (Spec 03 §13) can be tested: `delay_s` sleeps before the
call (or between stream chunks), `fail_with` raises a ProviderError.

FakeEmbedding is not random noise: it hashes folded words and character
trigrams into the vector, so texts sharing words (even with missing Turkish
letters or a typo) land near each other. That keeps retrieval tests meaningful
without a real model.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
import unicodedata
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EMBEDDING_DIM, EmbeddingProvider, EmbeddingTask, Vector, l2_normalize
from app.providers.human_check import HumanCheck, HumanCheckResult
from app.providers.llm import Finished, FinishReason, LLMEvent, LLMProvider, LLMRequest, TextDelta, TokenUsage
from app.providers.mailer import Mailer, MailMessage
from app.providers.object_store import (
    KEY,
    READ_CHUNK,
    Digest,
    ObjectExists,
    ObjectNotFound,
    ObjectStore,
    StoredObject,
    check_key,
)
from app.providers.reranker import RerankCandidate, Reranker, RerankScore

_FOLD = str.maketrans({"ı": "i", "İ": "i", "I": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
                       "ç": "c", "Ç": "c", "ö": "o", "Ö": "o", "ü": "u", "Ü": "u"})
_WORD = re.compile(r"\w+", re.UNICODE)


def fold(text: str) -> str:
    """Lowercase and strip diacritics, Turkish-aware (dotted and dotless I, both cases, become i)."""
    # Compatibility-decompose first so styled letters (e.g. mathematical bold) become plain ones
    # before case folding; decompose again because lowercasing can emit combining marks.
    text = unicodedata.normalize("NFKD", text).translate(_FOLD).lower()
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _features(text: str) -> list[str]:
    words = _WORD.findall(fold(text))
    feats = [f"w:{w}" for w in words]
    for w in words:
        padded = f"#{w}#"
        feats.extend(f"t:{padded[i:i + 3]}" for i in range(len(padded) - 2))
    return feats


# Frequent Turkish and English function words: shared by almost any two passages, they say nothing
# about relevance (folded forms).
_COMMON = frozenset(
    "kadar gibi olan olarak ile icin daha sonra once veya ancak her bir bu su o ise ayrica "
    "uzere dair gore olup oldugu edilir yapilir and with for from that this are was were has have".split()
)


def _content_stems(text: str) -> set[str]:
    from app.services.rag.query import STOPWORDS

    return {w[:5] for w in _WORD.findall(fold(text)) if len(w) >= 3 and w not in STOPWORDS and w not in _COMMON}


def _count_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


@dataclass
class _Injection:
    delay_s: float = 0.0
    fail_with: ProviderError | None = None

    async def apply(self) -> None:
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail_with is not None:
            raise self.fail_with


# --------------------------------------------------------------------------- LLM


@dataclass(frozen=True)
class FakeResponse:
    """One scripted LLM answer.

    `text` is streamed in `chunk_chars` pieces with `chunk_delay_s` between them.
    `fail_after_chunks` raises `error` after that many chunks (0 = before any
    output, i.e. a connect/first-token failure).
    """

    text: str = "Bu bir sahte cevaptır [S1]."
    chunk_chars: int = 12
    chunk_delay_s: float = 0.0
    first_token_delay_s: float = 0.0
    finish_reason: FinishReason = "stop"
    fail_after_chunks: int | None = None
    error: ProviderError | None = None

    @property
    def chunk_count(self) -> int:
        size = max(1, self.chunk_chars)
        return -(-len(self.text) // size)

    def __post_init__(self) -> None:
        if self.fail_after_chunks is not None and not 0 <= self.fail_after_chunks <= self.chunk_count:
            raise ValueError(
                f"fail_after_chunks={self.fail_after_chunks} can never trigger: the text has {self.chunk_count} chunk(s)"
            )


Responder = Callable[[LLMRequest], FakeResponse]


@dataclass
class FakeLLM(LLMProvider):
    """Scripted streaming LLM. Responses come from `responses` in order (last one repeats), or from `responder`."""

    responses: list[FakeResponse] = field(default_factory=lambda: [FakeResponse()])
    responder: Responder | None = None
    model_id: str = "fake-llm-1"
    name: str = "fake-llm"
    calls: list[LLMRequest] = field(default_factory=list)

    def _next(self, request: LLMRequest) -> FakeResponse:
        if self.responder is not None:
            return self.responder(request)
        index = min(len(self.calls) - 1, len(self.responses) - 1)
        return self.responses[index]

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.calls.append(request)
        response = self._next(request)
        if response.first_token_delay_s:
            await asyncio.sleep(response.first_token_delay_s)
        # A fresh copy per call: the scripted error is shared by every repeat of the response.
        scripted = response.error
        error = (
            ProviderError(scripted.kind, scripted.provider, scripted.detail, scripted.retry_after_s)
            if scripted is not None
            else ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "injected failure")
        )
        if scripted is not None:
            error.usage, error.partial = scripted.usage, scripted.partial
        if response.fail_after_chunks == 0:
            raise error
        size = max(1, response.chunk_chars)
        chunks = [response.text[i:i + size] for i in range(0, len(response.text), size)]
        produced_text = False
        for n, chunk in enumerate(chunks, 1):
            yield TextDelta(chunk)
            produced_text = produced_text or bool(chunk.strip())
            if response.fail_after_chunks is not None and n >= response.fail_after_chunks:
                error.partial = produced_text  # the same contract as the real adapter: not retried
                raise error
            if response.chunk_delay_s:
                await asyncio.sleep(response.chunk_delay_s)
        if not produced_text:
            kind = ProviderErrorKind.BLOCKED if response.finish_reason == "blocked" else ProviderErrorKind.EMPTY
            raise ProviderError(kind, self.name, f"no text, finish {response.finish_reason}")
        prompt_text = request.system + "".join(m.text for m in request.messages)
        yield Finished(response.finish_reason, TokenUsage(_count_tokens(prompt_text), _count_tokens(response.text)))


# --------------------------------------------------------------------- embedding


@dataclass
class FakeEmbedding(EmbeddingProvider):
    model_id: str = "fake-embedding-1"
    name: str = "fake-embedding"
    dim: int = EMBEDDING_DIM
    max_batch: int = 100
    injection: _Injection = field(default_factory=_Injection)
    calls: list[tuple[int, EmbeddingTask]] = field(default_factory=list)

    def vector(self, text: str) -> Vector:
        values = [0.0] * self.dim
        for feat in _features(text) or ["empty:"]:
            digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] & 1 else -1.0
            weight = 2.0 if feat.startswith("w:") else 1.0
            values[index] += sign * weight
        if not any(values):
            values[0] = 1.0
        return l2_normalize(values)

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[Vector]:
        if len(texts) > self.max_batch:
            raise ProviderError(ProviderErrorKind.BAD_REQUEST, self.name, "batch too large")
        self.calls.append((len(texts), task))
        await self.injection.apply()
        return [self.vector(t) for t in texts]


# ---------------------------------------------------------------------- reranker


@dataclass
class FakeReranker(Reranker):
    """Scores like a cross-encoder in shape: the share of the question's content words found in
    the passage, squared (0..1).

    Content words: folded, 3+ letters, not a question/stop word or a very common function word
    ("kadar", "gibi", "olan"); a word counts as found when a
    passage word shares its first five letters (Turkish suffixes). Coverage, not Jaccard, so a long
    passage that holds the answer scores high; squared, so one common shared word ("kadar") in an
    unrelated passage stays near zero. The answerability threshold (RAG-050) then means roughly
    the same in fake mode as with the real model."""

    name: str = "fake-reranker"
    injection: _Injection = field(default_factory=_Injection)
    calls: int = 0

    async def rerank(self, query: str, candidates: Sequence[RerankCandidate]) -> list[RerankScore]:
        self.calls += 1
        await self.injection.apply()
        q = _content_stems(query)
        scores = []
        for c in candidates:
            p = _content_stems(c.text)
            scores.append(RerankScore(c.id, (len(q & p) / len(q)) ** 2 if q else 0.0))
        order = sorted(range(len(scores)), key=lambda i: (-scores[i].score, i))
        return [scores[i] for i in order]


# ------------------------------------------------------------------ mail, captcha


@dataclass
class FakeMailer(Mailer):
    name: str = "fake-mailer"
    injection: _Injection = field(default_factory=_Injection)
    outbox: list[MailMessage] = field(default_factory=list)

    async def send(self, message: MailMessage) -> None:
        await self.injection.apply()
        self.outbox.append(message)


@dataclass
class FakeHumanCheck(HumanCheck):
    """Accepts only tokens in `valid_tokens` (default: "fake-pass"), solved on `hostname`."""

    name: str = "fake-human-check"
    valid_tokens: frozenset[str] = frozenset({"fake-pass"})
    hostname: str = "localhost"
    injection: _Injection = field(default_factory=_Injection)
    calls: list[str] = field(default_factory=list)

    async def verify(self, token: str, *, action: str, remote_ip: str | None = None) -> HumanCheckResult:
        self.calls.append(action)
        await self.injection.apply()
        if token in self.valid_tokens:
            return HumanCheckResult(ok=True, hostname=self.hostname)
        return HumanCheckResult(ok=False, reason="invalid_token")


class FakeObjectStore(ObjectStore):
    """In memory, with the same key rules, cap and no-replace behaviour as the real adapters."""

    name = "fake"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        # When each object was written; an object put into `objects` directly counts as old.
        self.written_at: dict[str, float] = {}

    async def put(
        self, key: str, institution_id: uuid.UUID, chunks: AsyncIterable[bytes], *, max_bytes: int
    ) -> StoredObject:
        check_key(key, institution_id)
        if key in self.objects:
            raise ObjectExists("object already stored")
        digest = Digest(max_bytes)
        parts: list[bytes] = []
        async for chunk in chunks:
            if not isinstance(chunk, bytes | bytearray | memoryview):
                raise TypeError("object chunks must be bytes")
            data = bytes(chunk)
            digest.add(data)
            parts.append(data)
        if key in self.objects:
            raise ObjectExists("object already stored")
        self.objects[key] = b"".join(parts)
        self.written_at[key] = time.time()
        return StoredObject(key, digest.size, digest.hexdigest)

    async def get(self, key: str, institution_id: uuid.UUID) -> AsyncIterator[bytes]:
        check_key(key, institution_id)
        data = self.objects.get(key)
        if data is None:
            raise ObjectNotFound("object not found")
        return _chunked(data)

    async def delete(self, key: str, institution_id: uuid.UUID) -> bool:
        check_key(key, institution_id)
        return self.objects.pop(key, None) is not None

    async def exists(self, key: str, institution_id: uuid.UUID) -> bool:
        check_key(key, institution_id)
        return key in self.objects

    async def stale_keys(self, older_than: timedelta) -> list[tuple[uuid.UUID, str]]:
        cutoff = time.time() - older_than.total_seconds()
        return [
            (uuid.UUID(key.split("/", 1)[0]), key)
            for key in list(self.objects)
            if KEY.fullmatch(key) and self.written_at.get(key, 0.0) < cutoff
        ]


async def _chunked(data: bytes) -> AsyncIterator[bytes]:
    for start in range(0, len(data), READ_CHUNK):
        yield data[start : start + READ_CHUNK]


class RecordingJobQueue:
    """Test job queue: remembers what was enqueued, runs nothing."""

    def __init__(self) -> None:
        self.enqueued: list[tuple[uuid.UUID, uuid.UUID]] = []

    async def enqueue(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> None:
        self.enqueued.append((institution_id, job_id))
