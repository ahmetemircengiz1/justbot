# covers: ING-050, ING-051, ING-052, ING-053
"""Embedding stage with the fake provider: dedupe, batches, token buckets, retries, checks."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

import pytest

from app.db import tenant_session
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EMBEDDING_DIM, EmbeddingTask, Vector
from app.providers.fakes import FakeEmbedding
from app.services.content.chunking import count_tokens
from app.services.content.embedding import (
    EmbeddingPipeline,
    EmbedItem,
    EmbedPolicy,
    TokenBucket,
    embedding_label,
    stored_embeddings,
)
from app.services.content.job_states import JobFailure

POLICY = EmbedPolicy(requests_per_minute=10_000, tokens_per_minute=10_000_000, max_batch_tokens=100_000)


class Clock:
    """Fake monotonic time; sleeping advances it."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _item(text: str) -> EmbedItem:
    return EmbedItem(hashlib.sha256(text.encode()).hexdigest(), text)


def _pipeline(provider, policy: EmbedPolicy = POLICY, clock: Clock | None = None, jitter: float = 1.0) -> EmbeddingPipeline:
    clock = clock or Clock()
    return EmbeddingPipeline(provider, policy, monotonic=clock.monotonic, sleep=clock.sleep, jitter=lambda: jitter)


class Scripted(FakeEmbedding):
    """Raises the scripted errors one per call, then answers like the fake."""

    def __init__(self, errors: Sequence[ProviderError] = (), **kwargs) -> None:
        super().__init__(**kwargs)
        self.errors = list(errors)
        self.texts: list[list[str]] = []

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[Vector]:
        self.texts.append(list(texts))
        if self.errors:
            raise self.errors.pop(0)
        return await super().embed(texts, task)


async def test_each_distinct_content_is_embedded_once_as_a_document() -> None:
    provider = Scripted()
    items = [_item("bir"), _item("iki"), _item("bir"), _item("üç")]
    result = await _pipeline(provider).embed(items)
    assert set(result) == {items[0].content_sha, items[1].content_sha, items[3].content_sha}
    assert provider.texts == [["bir", "iki", "üç"]]
    assert provider.calls == [(3, EmbeddingTask.DOCUMENT)]
    for sha, vector in result.items():
        assert len(vector) == EMBEDDING_DIM
        assert math.isclose(math.fsum(v * v for v in vector), 1.0, abs_tol=1e-9)
    assert result[items[0].content_sha] == provider.vector("bir")


async def test_known_vectors_are_reused_and_not_embedded_again() -> None:
    provider = Scripted()
    items = [_item("bir"), _item("iki")]
    stored = provider.vector("eski")
    result = await _pipeline(provider).embed(items, known={items[0].content_sha: stored, "other": stored})
    assert provider.texts == [["iki"]]
    assert result == {items[0].content_sha: stored, items[1].content_sha: provider.vector("iki")}


async def test_everything_known_makes_no_call() -> None:
    provider = Scripted()
    item = _item("bir")
    assert await _pipeline(provider).embed([item], known={item.content_sha: provider.vector("bir")})
    assert provider.texts == []


async def test_batches_respect_the_item_and_token_limits_in_order() -> None:
    provider = Scripted(max_batch=3)
    texts = [f"metin {i} " + "kelime " * (i % 4) for i in range(10)]
    budget = max(count_tokens(t) for t in texts) * 2
    policy = EmbedPolicy(requests_per_minute=10_000, tokens_per_minute=10_000_000, max_batch_tokens=budget)
    await _pipeline(provider, policy).embed([_item(t) for t in texts])
    assert [t for batch in provider.texts for t in batch] == texts
    assert all(1 <= len(batch) <= 3 for batch in provider.texts)
    assert all(sum(count_tokens(t) for t in batch) <= budget for batch in provider.texts)
    # Batches are full: the next text would not have fitted.
    for batch, following in zip(provider.texts, provider.texts[1:]):
        assert len(batch) == 3 or sum(count_tokens(t) for t in batch) + count_tokens(following[0]) > budget


async def test_a_text_longer_than_the_batch_budget_goes_alone() -> None:
    provider = Scripted()
    long = "kelime " * 200
    policy = EmbedPolicy(requests_per_minute=10_000, tokens_per_minute=10_000_000, max_batch_tokens=10)
    await _pipeline(provider, policy).embed([_item("a"), _item(long), _item("b")])
    assert provider.texts == [["a"], [long], ["b"]]


async def test_progress_is_reported_after_each_batch() -> None:
    provider = Scripted(max_batch=2)
    seen: list[tuple[int, int]] = []

    async def progress(done: int, total: int) -> None:
        seen.append((done, total))

    items = [_item(t) for t in ("a", "b", "c", "d", "e")]
    await _pipeline(provider).embed(items, known={items[0].content_sha: provider.vector("a")}, progress=progress)
    assert seen == [(1, 5), (3, 5), (5, 5)]


@pytest.mark.parametrize("kind", [ProviderErrorKind.TIMEOUT, ProviderErrorKind.RATE_LIMITED, ProviderErrorKind.UNAVAILABLE])
async def test_retryable_errors_back_off_exponentially_then_succeed(kind: ProviderErrorKind) -> None:
    clock = Clock()
    provider = Scripted([ProviderError(kind, "fake")] * 3)
    result = await _pipeline(provider, clock=clock).embed([_item("a")])
    assert len(result) == 1
    assert len(provider.texts) == 4
    assert clock.sleeps == [1.0, 2.0, 4.0]


async def test_backoff_is_capped_jittered_and_honours_retry_after() -> None:
    clock = Clock()
    policy = EmbedPolicy(
        requests_per_minute=10_000, tokens_per_minute=10_000_000, max_batch_tokens=100_000, max_attempts=6,
        backoff_base_s=10.0, backoff_max_s=30.0,
    )
    errors = [ProviderError(ProviderErrorKind.UNAVAILABLE, "fake")] * 4 + [
        ProviderError(ProviderErrorKind.RATE_LIMITED, "fake", retry_after_s=90.0)
    ]
    await _pipeline(Scripted(errors), policy, clock=clock, jitter=0.0).embed([_item("a")])
    assert clock.sleeps == [5.0, 10.0, 15.0, 15.0, 90.0]


async def test_a_rate_limit_that_outlasts_every_attempt_is_a_quota_failure() -> None:
    provider = Scripted([ProviderError(ProviderErrorKind.RATE_LIMITED, "fake")] * 5)
    with pytest.raises(JobFailure) as caught:
        await _pipeline(provider).embed([_item("a")])
    assert caught.value.code == "embedding_quota"
    assert len(provider.texts) == 5


async def test_our_own_budget_refusal_fails_at_once_as_quota() -> None:
    provider = Scripted([ProviderError(ProviderErrorKind.QUOTA, "fake")])
    with pytest.raises(JobFailure) as caught:
        await _pipeline(provider).embed([_item("a")])
    assert caught.value.code == "embedding_quota"
    assert len(provider.texts) == 1


async def test_an_outage_outlasting_every_attempt_propagates_to_the_job_runner() -> None:
    provider = Scripted([ProviderError(ProviderErrorKind.UNAVAILABLE, "fake")] * 5)
    with pytest.raises(ProviderError) as caught:
        await _pipeline(provider).embed([_item("a")])
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE
    assert len(provider.texts) == 5


@pytest.mark.parametrize("kind", [ProviderErrorKind.AUTH, ProviderErrorKind.BAD_REQUEST, ProviderErrorKind.BLOCKED])
async def test_permanent_errors_are_not_retried(kind: ProviderErrorKind) -> None:
    clock = Clock()
    provider = Scripted([ProviderError(kind, "fake")])
    with pytest.raises(ProviderError):
        await _pipeline(provider, clock=clock).embed([_item("a")])
    assert len(provider.texts) == 1 and clock.sleeps == []


class Broken(FakeEmbedding):
    def __init__(self, answer) -> None:
        super().__init__()
        self.answer = answer

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[Vector]:
        return self.answer(texts)


@pytest.mark.parametrize(
    "answer",
    [
        lambda texts: [],
        lambda texts: [(1.0,) + (0.0,) * (EMBEDDING_DIM - 1)] * (len(texts) + 1),
        lambda texts: [(1.0,) * EMBEDDING_DIM for _ in texts],
        lambda texts: [(1.0,) + (0.0,) * (EMBEDDING_DIM - 2) for _ in texts],
        lambda texts: [(math.nan,) + (0.0,) * (EMBEDDING_DIM - 1) for _ in texts],
    ],
    ids=["none", "too many", "not unit", "short", "nan"],
)
async def test_bad_vectors_never_come_out(answer) -> None:
    with pytest.raises(ProviderError) as caught:
        await _pipeline(Broken(answer)).embed([_item("a")])
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE


async def test_requests_per_minute_are_paced() -> None:
    clock = Clock()
    provider = Scripted(max_batch=1)
    policy = EmbedPolicy(requests_per_minute=2, tokens_per_minute=10_000_000, max_batch_tokens=100_000)
    await _pipeline(provider, policy, clock=clock).embed([_item(t) for t in ("a", "b", "c", "d")])
    # A burst of two, then one request every 30 seconds.
    assert clock.now == pytest.approx(60.0)


async def test_tokens_per_minute_are_paced() -> None:
    clock = Clock()
    provider = Scripted(max_batch=1)
    text = "kelime " * 50
    cost = count_tokens(text)
    policy = EmbedPolicy(requests_per_minute=10_000, tokens_per_minute=cost * 2, max_batch_tokens=100_000)
    await _pipeline(provider, policy, clock=clock).embed([_item(text + str(i)) for i in range(4)])
    assert clock.now == pytest.approx(60.0, rel=0.05)


async def test_a_take_larger_than_the_bucket_waits_for_a_full_bucket() -> None:
    clock = Clock()
    bucket = TokenBucket(1.0, 10.0, monotonic=clock.monotonic, sleep=clock.sleep)
    await bucket.take(4)
    await bucket.take(100)  # takes the whole bucket after refilling
    assert clock.now == pytest.approx(4.0)
    await bucket.take(1)
    assert clock.now == pytest.approx(5.0)


def test_give_back_returns_tokens_up_to_capacity() -> None:
    bucket = TokenBucket(1, 2, monotonic=lambda: 0.0)
    assert bucket.try_take(2) and not bucket.try_take(1)
    bucket.give_back(5)
    assert bucket.try_take(2) and not bucket.try_take(1)


def test_try_take_can_leave_a_reserve() -> None:
    bucket = TokenBucket(1, 4, monotonic=lambda: 0.0)
    assert bucket.try_take(1, keep=2) and bucket.try_take(1, keep=2) and not bucket.try_take(1, keep=2)
    assert bucket.try_take(1) and bucket.try_take(1) and not bucket.try_take(1)


async def test_try_take_never_waits_and_refills_with_time() -> None:
    clock = Clock()
    bucket = TokenBucket(1.0, 2.0, monotonic=clock.monotonic, sleep=clock.sleep)
    assert bucket.try_take(1) and bucket.try_take(1) and not bucket.try_take(1)
    assert clock.now == 0  # refused at once
    await clock.sleep(1.0)
    assert bucket.try_take(1) and not bucket.try_take(1)


def test_label_carries_model_and_dimension() -> None:
    assert embedding_label(FakeEmbedding()) == f"fake-embedding-1@{EMBEDDING_DIM}"
    with pytest.raises(ValueError):
        embedding_label(FakeEmbedding(model_id="m" * 80))


@pytest.mark.parametrize(
    "values",
    [
        {"requests_per_minute": 0},
        {"tokens_per_minute": 0},
        {"max_batch_tokens": 0},
        {"max_attempts": 0},
        {"backoff_base_s": 0.0},
        {"backoff_base_s": 10.0, "backoff_max_s": 5.0},
    ],
)
def test_policy_is_checked(values: dict) -> None:
    base = {"requests_per_minute": 1, "tokens_per_minute": 1, "max_batch_tokens": 1}
    with pytest.raises(ValueError):
        EmbedPolicy(**{**base, **values})


@pytest.mark.db
async def test_stored_vectors_are_found_only_under_the_same_label_and_institution(app_db, superuser_conn) -> None:
    from tests.content_seed import seed_content
    from tests.test_members import new_institution

    iid, _ = await new_institution(superuser_conn)
    other, _ = await new_institution(superuser_conn)
    mine = await seed_content(superuser_conn, iid, "E1")
    theirs = await seed_content(superuser_conn, other, "E2")
    vector = "[" + ",".join(["0.0"] * (EMBEDDING_DIM - 1) + ["1.0"]) + "]"
    for chunk, label in ((mine.chunk, "m@768"), (theirs.chunk, "m@768")):
        await superuser_conn.execute(
            "UPDATE chunks SET embedding = $2::vector, embedding_model = $3 WHERE id = $1", chunk, vector, label
        )
    shas = [
        await superuser_conn.fetchval("SELECT content_sha FROM chunks WHERE id = $1", c) for c in (mine.chunk, theirs.chunk)
    ]
    async with tenant_session(app_db, iid) as s:
        found = await stored_embeddings(s, iid, shas, "m@768")
        assert set(found) == {shas[0]}
        assert found[shas[0]] == (0.0,) * (EMBEDDING_DIM - 1) + (1.0,)
        assert all(type(v) is float for v in found[shas[0]])
        assert await stored_embeddings(s, iid, shas, "other@768") == {}
        # A chunk not embedded yet is not a stored vector.
        await superuser_conn.execute("UPDATE chunks SET embedding = NULL, embedding_model = NULL WHERE id = $1", mine.chunk)
        assert await stored_embeddings(s, iid, shas, "m@768") == {}


def test_wiring_picks_the_adapter_by_mode() -> None:
    from app.config import Environment, Settings
    from app.providers import build_embedding, fake_providers
    from app.providers.gemini_embedding import GeminiEmbedding
    from app.services.content.embedding import policy_from

    fake = Settings(justbot_env=Environment.LOCAL)
    providers = fake_providers()
    assert build_embedding(fake, providers) is providers.embedding
    assert build_embedding(fake, None) is None
    real = Settings(
        justbot_env=Environment.LOCAL, provider_mode="real", gemini_api_key="k", llm_model_id="gemini-3-test-llm-001",
        embedding_model_id="gemini-embedding-001", embedding_requests_per_minute=7, embedding_tokens_per_minute=8,
        embedding_batch_tokens=9,
    )
    adapter = build_embedding(real, None)
    assert isinstance(adapter, GeminiEmbedding) and adapter.model_id == "gemini-embedding-001"
    assert policy_from(real) == EmbedPolicy(requests_per_minute=7, tokens_per_minute=8, max_batch_tokens=9)
