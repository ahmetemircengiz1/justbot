# covers: SEC-063, SEC-065, RAG-120
"""Token quota ledger against real Redis: atomic reservations, corrections, the one warning a
period, and the metered providers (fake LLM and embedding)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EmbeddingTask
from app.providers.fakes import FakeEmbedding, FakeLLM, FakeResponse
from app.providers.llm import GenerationConfig, LLMMessage, LLMRequest, TokenUsage
from app.services.limits.quota import (
    KEY_PREFIX,
    Budget,
    MeteredEmbedding,
    MeteredLLM,
    QuotaExhausted,
    QuotaMeter,
    QuotaScope,
    QuotaSettings,
    TokenLedger,
    budgets_for,
    estimate_llm,
    metered,
    text_tokens,
)

pytestmark = pytest.mark.redis

# Redis expires keys by its own wall clock (EXAT), which no freeze reaches: a fixed "now" in
# the past would make every key vanish as it is written. The test day lies far ahead instead.
NOW = datetime(2099, 12, 14, 9, 0, tzinfo=UTC)
END = datetime(2099, 12, 15, 0, 0, tzinfo=UTC)


def uid() -> str:
    return uuid.uuid4().hex


def budget(limit: int, name: str = "bot", warn: int | None = None) -> Budget:
    return Budget(name, f"test:{uid()}", limit, END, limit if warn is None else warn)  # type: ignore[arg-type]


async def used(redis, b: Budget) -> int:
    return int(await redis.get(KEY_PREFIX + b.key) or 0)


def settings(**over) -> QuotaSettings:
    values = {"platform_daily": 10**9, "institution_monthly": 10**8, "bot_daily": 10_000, "bot_daily_max": 50_000,
              "warn_percent": 80, "zone": "Europe/Istanbul"}
    values.update(over)
    return QuotaSettings(**values)


@dataclass
class RecordingNotifier:
    warned: list[tuple[str, str]] = field(default_factory=list)

    async def warn(self, scope: QuotaScope, budget: Budget) -> None:
        self.warned.append((scope.bot_id, budget.name))


def request(question: str = "Yaz okulu ne zaman?", max_out: int = 100) -> LLMRequest:
    return LLMRequest(system="sys", messages=(LLMMessage("user", question),), config=GenerationConfig(max_output_tokens=max_out))


# --- the ledger ----------------------------------------------------------------------------------


async def test_a_reservation_books_every_budget_and_a_correction_moves_it(redis_client) -> None:
    ledger = TokenLedger(redis_client)
    a, b = budget(1000), budget(5000)
    reservation = await ledger.reserve([a, b], 300)
    assert (await used(redis_client, a), await used(redis_client, b)) == (300, 300)
    await ledger.settle(reservation, 120)
    assert (await used(redis_client, a), await used(redis_client, b)) == (120, 120)
    reservation = await ledger.reserve([a, b], 100)
    await ledger.settle(reservation, 900)  # billed beyond the estimate: still booked
    assert await used(redis_client, a) == 1020
    with pytest.raises(QuotaExhausted):
        await ledger.reserve([a, b], 1)


async def test_a_refusal_books_nothing(redis_client) -> None:
    ledger = TokenLedger(redis_client)
    wide, narrow = budget(10_000, "platform"), budget(100)
    await ledger.reserve([wide, narrow], 80)
    with pytest.raises(QuotaExhausted) as refused:
        await ledger.reserve([wide, narrow], 21)
    assert refused.value.budget == narrow
    assert (await used(redis_client, wide), await used(redis_client, narrow)) == (80, 80)
    await ledger.reserve([wide, narrow], 20)  # exactly to the ceiling
    assert await used(redis_client, narrow) == 100


async def test_concurrent_reservations_never_pass_the_ceiling(redis_client) -> None:
    ledger = TokenLedger(redis_client)
    b = budget(1000)

    async def one() -> bool:
        try:
            await ledger.reserve([b], 100)
            return True
        except QuotaExhausted:
            return False

    results = await asyncio.gather(*(one() for _ in range(40)))
    assert sum(results) == 10 and await used(redis_client, b) == 1000


async def test_a_correction_never_goes_below_zero(redis_client) -> None:
    ledger = TokenLedger(redis_client)
    b = budget(1000)
    reservation = await ledger.reserve([b], 50)
    await redis_client.set(KEY_PREFIX + b.key, 10)  # e.g. a period rolled over
    await ledger.settle(reservation, 0)
    assert await used(redis_client, b) == 0


async def test_the_warning_is_reported_once_a_period(redis_client) -> None:
    ledger = TokenLedger(redis_client)
    b = budget(1000, warn=800)
    first = await ledger.reserve([b], 900)
    assert await redis_client.get(KEY_PREFIX + "warned:" + b.key) is None  # an estimate alone never warns
    assert await ledger.settle(first, 700) == []
    assert await ledger.settle(await ledger.reserve([b], 100), 100) == [b]  # billed total 800
    assert await ledger.settle(await ledger.reserve([b], 100), 100) == []  # once a period


async def test_booked_periods_expire_after_their_end(redis_client) -> None:
    ledger = TokenLedger(redis_client)
    b = budget(1000)
    await ledger.reserve([b], 5)
    expire_at = await redis_client.expiretime(KEY_PREFIX + b.key)
    assert expire_at == int((END + timedelta(days=1)).timestamp())


@pytest.fixture
async def dead_redis(redis_settings):
    from app.redis_client import create_redis

    client = create_redis(redis_settings.model_copy(update={"redis_port": 1}))
    yield client
    await client.aclose()


async def test_an_unreachable_ledger_refuses_the_call(dead_redis) -> None:
    llm = FakeLLM()
    meter = QuotaMeter(TokenLedger(dead_redis), settings(), lambda: NOW)
    with metered(QuotaScope(uid(), uid())), pytest.raises(ProviderError) as refused:
        await MeteredLLM(llm, meter).generate(request())
    assert refused.value.kind == ProviderErrorKind.QUOTA and llm.calls == []


# --- budgets of a call -----------------------------------------------------------------------------


def test_budgets_are_the_platform_day_the_institution_month_and_the_bot_day() -> None:
    scope = QuotaScope("inst", "bot")
    platform, institution, bot = budgets_for(scope, settings(), datetime(2026, 12, 31, 22, 30, tzinfo=UTC))
    # 01:30 on 1 January in Istanbul: a new day and a new month there.
    assert platform.key == "platform:2027-01-01" and bot.key == "bot:bot:2027-01-01"
    assert institution.key == "institution:inst:2027-01"
    assert platform.period_end == datetime(2027, 1, 1, 21, 0, tzinfo=UTC)
    assert institution.period_end == datetime(2027, 1, 31, 21, 0, tzinfo=UTC)
    assert (bot.limit, bot.warn_at) == (10_000, 8000)


@pytest.mark.parametrize(("own", "limit"), [(None, 10_000), (2000, 2000), (999_999, 50_000), (0, 10_000), (-5, 10_000),
                                            ("3000", 10_000), (True, 10_000), (2.5, 10_000)])
def test_a_bot_sets_its_own_day_within_the_cap(own, limit) -> None:
    scope = QuotaScope("i", "b", bot_settings={} if own is None else {"daily_token_budget": own})
    assert budgets_for(scope, settings(), NOW)[2].limit == limit


@pytest.mark.parametrize(("row", "limit"), [(0, 10**8), (5000, 5000)])
def test_an_institution_without_its_own_budget_has_the_platform_default(row, limit) -> None:
    assert budgets_for(QuotaScope("i", "b", institution_monthly=row), settings(), NOW)[1].limit == limit


def test_an_estimate_covers_the_prompt_and_the_output_ceiling() -> None:
    req = request("x" * 30, max_out=200)
    assert estimate_llm(req) == text_tokens(["sys", "x" * 30]) + 200 == 11 + 200
    assert text_tokens([""]) == 1


# --- metered providers -----------------------------------------------------------------------------


def meter_for(redis_client, **over) -> tuple[QuotaMeter, RecordingNotifier]:
    notifier = RecordingNotifier()
    return QuotaMeter(TokenLedger(redis_client), settings(**over), lambda: NOW, notifier), notifier


async def bot_used(redis_client, scope: QuotaScope, **over) -> int:
    return await used(redis_client, budgets_for(scope, settings(**over), NOW)[2])


async def test_a_completed_answer_books_what_was_billed(redis_client) -> None:
    meter, _ = meter_for(redis_client)
    scope = QuotaScope(uid(), uid())
    with metered(scope):
        result = await MeteredLLM(FakeLLM(), meter).generate(request())
    assert result.usage is not None
    assert await bot_used(redis_client, scope) == result.usage.input_tokens + result.usage.output_tokens


async def test_an_unknown_usage_keeps_the_estimate(redis_client) -> None:
    meter, _ = meter_for(redis_client)
    scope = QuotaScope(uid(), uid())
    error = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-llm")  # no usage: may have been billed
    with metered(scope), pytest.raises(ProviderError):
        await MeteredLLM(FakeLLM([FakeResponse(fail_after_chunks=1, error=error)]), meter).generate(request())
    assert await bot_used(redis_client, scope) == estimate_llm(request())


async def test_a_failure_with_a_count_books_the_count(redis_client) -> None:
    meter, _ = meter_for(redis_client)
    scope = QuotaScope(uid(), uid())
    error = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-llm")
    error.usage = TokenUsage(40, 7)
    with metered(scope), pytest.raises(ProviderError):
        await MeteredLLM(FakeLLM([FakeResponse(fail_after_chunks=1, error=error)]), meter).generate(request())
    assert await bot_used(redis_client, scope) == 47


async def test_a_client_that_leaves_still_pays(redis_client) -> None:
    meter, _ = meter_for(redis_client)
    scope = QuotaScope(uid(), uid())
    llm = MeteredLLM(FakeLLM([FakeResponse(text="a" * 200, chunk_chars=10, chunk_delay_s=0.01)]), meter)

    async def read_one() -> None:
        with metered(scope):
            stream = llm.stream(request())
            await anext(stream)
            await asyncio.sleep(1)  # the client goes away mid-answer

    reader = asyncio.ensure_future(read_one())
    await asyncio.sleep(0.05)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    await meter.drain()
    assert await bot_used(redis_client, scope) == estimate_llm(request())


async def test_an_abandoned_stream_keeps_the_estimate(redis_client) -> None:
    meter, _ = meter_for(redis_client)
    scope = QuotaScope(uid(), uid())
    with metered(scope):
        stream = MeteredLLM(FakeLLM([FakeResponse(text="b" * 100, chunk_chars=10)]), meter).stream(request())
        await anext(stream)
        await stream.aclose()
    await meter.drain()
    assert await bot_used(redis_client, scope) == estimate_llm(request())


async def test_an_exhausted_budget_makes_no_call(redis_client) -> None:
    meter, _ = meter_for(redis_client, bot_daily=50)
    scope = QuotaScope(uid(), uid())
    llm = FakeLLM()
    with metered(scope), pytest.raises(ProviderError) as refused:
        await MeteredLLM(llm, meter).generate(request(max_out=100))
    assert refused.value.kind == ProviderErrorKind.QUOTA and llm.calls == []
    assert await bot_used(redis_client, scope, bot_daily=50) == 0


async def test_a_call_outside_any_scope_is_refused(redis_client) -> None:
    meter, _ = meter_for(redis_client)
    llm, embedding = FakeLLM(), FakeEmbedding()
    with pytest.raises(ProviderError) as refused:
        await MeteredLLM(llm, meter).generate(request())
    assert refused.value.kind == ProviderErrorKind.QUOTA and llm.calls == []
    with pytest.raises(ProviderError):
        await MeteredEmbedding(embedding, meter).embed(["a"], EmbeddingTask.QUERY)
    assert embedding.calls == []


async def test_embeddings_book_their_estimate(redis_client) -> None:
    meter, _ = meter_for(redis_client)
    scope = QuotaScope(uid(), uid())
    inner = FakeEmbedding()
    wrapped = MeteredEmbedding(inner, meter)
    assert (wrapped.name, wrapped.model_id, wrapped.dim, wrapped.max_batch) == (inner.name, inner.model_id, inner.dim, inner.max_batch)
    with metered(scope):
        vectors = await wrapped.embed(["a" * 30, "b" * 30], EmbeddingTask.DOCUMENT)
    assert len(vectors) == 2 and await bot_used(redis_client, scope) == 20


async def test_owners_are_warned_once_when_a_budget_passes_its_share(redis_client) -> None:
    meter, notifier = meter_for(redis_client, bot_daily=1000)
    scope = QuotaScope(uid(), uid())
    embedding = MeteredEmbedding(FakeEmbedding(), meter)
    with metered(scope):
        for _ in range(9):  # 100 tokens each: the share (800) is reached by the 8th
            await embedding.embed(["a" * 300], EmbeddingTask.QUERY)
    await meter.drain()
    assert notifier.warned == [(scope.bot_id, "bot")]
    assert await bot_used(redis_client, scope, bot_daily=1000) == 900


async def test_a_failing_notice_never_fails_the_call(redis_client) -> None:
    class Broken:
        tried = 0

        async def warn(self, scope, budget) -> None:
            Broken.tried += 1
            raise RuntimeError("smtp down")

    meter = QuotaMeter(TokenLedger(redis_client), settings(bot_daily=100), lambda: NOW, Broken())
    scope = QuotaScope(uid(), uid())
    with metered(scope):
        await MeteredEmbedding(FakeEmbedding(), meter).embed(["a" * 270], EmbeddingTask.QUERY)
    await meter.drain()
    assert Broken.tried == 1
    await meter._notify(scope, budgets_for(scope, settings(), NOW)[2])  # the notice swallows its failure
    assert Broken.tried == 2


# --- review round 1 ---------------------------------------------------------------------------------


async def test_estimates_of_calls_still_running_never_warn(redis_client) -> None:
    ledger = TokenLedger(redis_client)
    b = budget(1000, warn=800)
    await ledger.reserve([b], 700)  # a call still running: its estimate is booked, not billed
    small = await ledger.reserve([b], 200)
    assert await ledger.settle(small, 150) == []  # 850 booked, 150 billed: no warning
    assert await redis_client.get(KEY_PREFIX + "warned:" + b.key) is None


async def test_an_unreachable_ledger_is_transient_for_a_job(dead_redis) -> None:
    from app.services.content.embedding import EmbeddingPipeline, EmbedItem
    from app.services.content.job_states import JobFailure
    from app.services.limits.quota import LedgerUnavailable
    from tests.test_embedding_pipeline import POLICY

    meter = QuotaMeter(TokenLedger(dead_redis), settings(), lambda: NOW)
    embedding = FakeEmbedding()

    async def no_wait(_: float) -> None:
        return None

    with metered(QuotaScope(uid(), uid())), pytest.raises(LedgerUnavailable) as refused:
        await EmbeddingPipeline(MeteredEmbedding(embedding, meter), POLICY, sleep=no_wait).embed([EmbedItem("s", "metin")])
    assert not isinstance(refused.value, JobFailure) and refused.value.kind == ProviderErrorKind.QUOTA
    assert embedding.calls == []


@pytest.mark.parametrize(("kind", "booked"), [
    (ProviderErrorKind.RATE_LIMITED, 0),
    (ProviderErrorKind.BAD_REQUEST, 0),
    (ProviderErrorKind.AUTH, 0),
    (ProviderErrorKind.UNAVAILABLE, 100),  # a 5xx may have done the work: the estimate stands
    (ProviderErrorKind.TIMEOUT, 100),
])
async def test_a_refusal_before_any_work_bills_nothing(redis_client, kind, booked) -> None:
    meter, _ = meter_for(redis_client)
    scope = QuotaScope(uid(), uid())
    inner = FakeEmbedding()
    inner.injection.fail_with = ProviderError(kind, "fake-embedding")
    with metered(scope), pytest.raises(ProviderError):
        await MeteredEmbedding(inner, meter).embed(["a" * 300], EmbeddingTask.QUERY)
    assert await bot_used(redis_client, scope) == booked


async def test_an_llm_refused_before_any_output_bills_nothing(redis_client) -> None:
    meter, _ = meter_for(redis_client)
    scope = QuotaScope(uid(), uid())
    error = ProviderError(ProviderErrorKind.RATE_LIMITED, "fake-llm")
    with metered(scope), pytest.raises(ProviderError):
        await MeteredLLM(FakeLLM([FakeResponse(fail_after_chunks=0, error=error)]), meter).generate(request())
    assert await bot_used(redis_client, scope) == 0
    cut = ProviderError(ProviderErrorKind.RATE_LIMITED, "fake-llm")
    with metered(scope), pytest.raises(ProviderError):  # output already sent: it was billed
        await MeteredLLM(FakeLLM([FakeResponse(text="x" * 40, chunk_chars=10, fail_after_chunks=2, error=cut)]), meter).generate(request())
    assert await bot_used(redis_client, scope) == estimate_llm(request())


# --- review round 2 ---------------------------------------------------------------------------------


async def test_a_ledger_blip_mid_document_keeps_the_batches_already_embedded() -> None:
    from app.services.content.embedding import EmbeddingPipeline, EmbedItem
    from app.services.limits.quota import LedgerUnavailable
    from tests.test_embedding_pipeline import POLICY

    class Blip(FakeEmbedding):
        def __init__(self) -> None:
            super().__init__(max_batch=1)
            self.failed = False

        async def embed(self, texts, task):
            if len(self.calls) == 2 and not self.failed:  # the third batch meets the blip once
                self.failed = True
                raise LedgerUnavailable("fake-embedding")
            return await super().embed(texts, task)

    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)

    provider = Blip()
    items = [EmbedItem(f"s{i}", f"metin {i}") for i in range(4)]
    vectors = await EmbeddingPipeline(provider, POLICY, sleep=wait, jitter=lambda: 0.0).embed(items)
    assert len(vectors) == 4 and len(provider.calls) == 4  # no batch embedded twice
    assert waits  # waited out in the pipeline, not by a job retry


async def test_one_failing_owner_never_keeps_the_notice_from_the_others() -> None:
    from app.providers.fakes import FakeMailer
    from app.services.limits.quota_notice import OwnerBudgetNotifier

    class FirstFails(FakeMailer):
        async def send(self, message) -> None:
            if not getattr(self, "failed", False):
                self.failed = True
                raise ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-mailer")
            await super().send(message)

    mailer = FirstFails()
    notifier = OwnerBudgetNotifier(None, mailer, 80)  # type: ignore[arg-type]

    async def owners(scope):
        return ["a@x.edu.tr", "b@x.edu.tr", "c@x.edu.tr"], "Uni", "Bot"

    notifier._recipients = owners  # type: ignore[method-assign]
    await notifier.warn(QuotaScope(uid(), uid()), Budget("bot", "k", 10, END, 8))
    assert [m.to for m in mailer.outbox] == ["b@x.edu.tr", "c@x.edu.tr"]


# --- review round 3 ---------------------------------------------------------------------------------


async def test_the_worker_finishes_notices_before_it_closes_the_database() -> None:
    from types import SimpleNamespace

    from app.workers.tasks import _stop_jobs

    order: list[str] = []

    class SlowNotifier:
        async def warn(self, scope, budget) -> None:
            await asyncio.sleep(0.05)
            order.append("notice")

    class Closing:
        def __init__(self, name: str) -> None:
            self.name = name

        async def dispose(self) -> None:
            order.append(self.name)

        async def aclose(self) -> None:
            order.append(self.name)

    meter = QuotaMeter(TokenLedger.__new__(TokenLedger), settings(), lambda: NOW, SlowNotifier())
    meter._warn(QuotaScope(uid(), uid()), [budget(10)])
    state = SimpleNamespace(quota_meter=meter, job_db=Closing("db"), job_redis=Closing("redis"))
    await _stop_jobs(state)  # type: ignore[arg-type]
    assert order[:3] == ["notice", "db", "redis"]
