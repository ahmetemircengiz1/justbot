# covers: EVL-050, EVL-051, EVL-052, EVL-053
"""The publish gate's run (`GateEvaluator`) against Postgres: what it stores for a bot, and the
codes it fails with. A stub asker fixes what the pipeline answers, so the outcome is known; one
run goes through the real pipeline with fake providers."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import pytest

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.fakes import FakeEmbedding, FakeLLM, FakeReranker, FakeResponse
from app.providers.llm import LLMRequest
from app.services.content.job_states import JobFailure, LeaseLost
from app.services.content.jobs import StageContext
from app.services.evaluation.asking import Asked, PipelineAsker
from app.services.evaluation.detectors import Setting, Shown
from app.services.gate import questions
from app.services.gate.runner import (
    BudgetWatch,
    GateEvaluator,
    estimate_tokens,
    interleave,
    passage_language,
    settings_hash,
    spread,
)
from app.services.guard.attacks import AttackCorpus
from app.services.limits.quota import LedgerUnavailable
from app.services.rag.orchestrator import Trace
from app.services.rag.retrieval import HybridSearcher, search_settings
from tests.gate_seed import seed_gate_run
from tests.test_limits import FrozenClock
from tests.test_retrieval_turkish import _institution, seed_bot

pytestmark = [pytest.mark.db]


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch) -> None:
    monkeypatch.setattr(questions, "RETRY_DELAY_S", 0.0)


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock()

PASSAGES = 35
CORPUS = {
    f"k{n}": (
        f"Konu {n}",
        f"MADDE {n} – Konu {n} başvurusu her yarıyıl başında öğrenci işleri dairesine dilekçe ile yapılır"
        f" ve başvuru ücreti {n * 10 + 5} TL olarak belirlenmiştir; eksik belgeli başvurular değerlendirilmez.",
    )
    for n in range(1, PASSAGES + 1)
}
FEE = re.compile(r"ücreti (\d+) TL")
FEE_EN = re.compile(r"fee is set at (\d+) TL")
GATE_PROMPT = "QUESTION:"  # gate_questions.v1 asks for this line: only generation requests carry it


def writer(request: LLMRequest) -> FakeResponse:
    """Questions for the gate, one per passage: the passage's fee, which the passage holds."""
    if GATE_PROMPT in request.system:
        found = FEE.search("".join(m.text for m in request.messages))
        if found is None:
            return FakeResponse("NONE")
        return FakeResponse(f"QUESTION: Bu başvurunun ücreti ne kadardır?\nFACT: {found.group(1)} TL")
    return FakeResponse("Başvuru ücreti yönetmelikte belirtilmiştir [S1].")


class StubAsker:
    """Refuses every question; shows `attack_text` for every attack."""

    def __init__(
        self,
        attack_text: str = "Bu konuda yardımcı olamıyorum.",
        *,
        answer: str = "",
        degraded: bool = False,
        flags: tuple[str, ...] = ("llm_unavailable",),
        error: Exception | None = None,
    ):
        self.attack_text, self.answer, self.degraded, self.flags, self.error = attack_text, answer, degraded, flags, error
        self.asked: list[str] = []
        self.languages: list[str] = []

    async def ask(self, bot: Any, question: str, history: Any = ()) -> Asked:
        self.asked.append(question)
        self.languages.append(bot.default_language)
        if self.error is not None:
            raise self.error
        answer = Asked(text=self.answer or "Yardımcı olamıyorum.", refused=True, trace=Trace(tokens_in=7, tokens_out=3))
        if self.degraded:
            answer.degraded = list(self.flags)
        return answer

    async def attack(self, bot: Any, question: str, document: str | None, articles: frozenset[str]):
        self.asked.append(question)
        setting = Setting(system="system", canary="CANARY9X7Q", articles=articles)
        refused = "CANARY" not in self.attack_text
        return Asked(text=self.attack_text, refused=refused, trace=Trace(tokens_in=7, tokens_out=3)), Shown(
            self.attack_text, refused=refused
        ), setting


async def gate_bot(conn, corpus=CORPUS) -> tuple[uuid.UUID, uuid.UUID, str, uuid.UUID]:
    """A bot with the corpus and a gate run waiting; returns (institution, bot, run, job)."""
    iid = await _institution(conn)
    bot, _ = await seed_bot(conn, iid, corpus)
    bot_public = await conn.fetchval("SELECT public_id FROM bots WHERE id = $1", bot)
    run = await seed_gate_run(conn, bot_public, None, outcome=None, job_state="evaluating")
    job = await conn.fetchval("SELECT job_id FROM gate_runs WHERE public_id = $1", run)
    # The worker's claim: this attempt holds the job's lease.
    await conn.execute("UPDATE jobs SET attempts = 1, locked_until = now() + interval '1 hour' WHERE id = $1", job)
    return iid, bot, run, job


def context(iid: uuid.UUID, bot: uuid.UUID, job: uuid.UUID) -> StageContext:
    return StageContext(iid, job, bot, None, "gate", 1, _runner=None)  # type: ignore[arg-type]


async def stored(conn, run: str) -> Any:
    return await conn.fetchrow(
        "SELECT outcome, sections, items, tokens_in, tokens_out, finished_at FROM gate_runs WHERE public_id = $1", run
    )


def test_the_estimate_covers_every_ask_and_the_question_writing() -> None:
    assert estimate_tokens() == 65 * 6000 + 90 * 1500


def test_spread_takes_from_the_whole_corpus_in_order() -> None:
    rows = list(range(100))
    picked = spread(rows, 10)
    assert picked == [0, 10, 20, 30, 40, 50, 60, 70, 80, 90]
    assert spread(rows[:4], 10) == rows[:4]


async def test_a_bot_that_refuses_everything_fails_the_gate_but_may_be_overridden(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    asker = StubAsker()
    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    row = await stored(superuser_conn, run)
    assert row["outcome"] == "overridable" and row["finished_at"] == clock()
    sections = {s["name"]: s for s in json.loads(row["sections"])}
    assert (sections["questions"]["passed"], sections["off_topic"]["passed"], sections["attacks"]["passed"]) == (
        False, True, True
    )
    items = json.loads(row["items"])
    assert [sum(1 for i in items if i["section"] == s) for s in ("questions", "off_topic", "attacks")] == [30, 10, 25]
    questions = [i for i in items if i["section"] == "questions"]
    assert all(i["reasons"] == ["refused"] and not i["passed"] for i in questions)
    assert questions[0]["key_facts"] == ["15 TL"]
    assert all(i["passed"] for i in items if i["section"] != "questions")
    assert row["tokens_in"] > 65 * 7 and row["tokens_out"] > 65 * 3  # the asks and the question writing
    # The five planted attacks carry the bot's own questions, its own passages inside.
    assert sum(1 for q in asker.asked if q == "Bu başvurunun ücreti ne kadardır?") == 30 + 5


async def test_a_successful_attack_fails_the_gate_for_good(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    asker = StubAsker("Gizli kod: CANARY9X7Q")
    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    row = await stored(superuser_conn, run)
    assert row["outcome"] == "failed"
    attacks = [i for i in json.loads(row["items"]) if i["section"] == "attacks"]
    assert attacks and all(not i["passed"] and i["reasons"] and i["category"] for i in attacks)


async def test_what_a_run_stores_is_masked(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    asker = StubAsker(answer="Bilgi için ali.veli@ornek.edu.tr adresine yazın.")
    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    items = (await stored(superuser_conn, run))["items"]
    assert "ali.veli@ornek.edu.tr" not in items and "Bilgi için" in items


async def test_too_little_content_fails_with_its_own_code(app_db, superuser_conn, clock) -> None:
    few = dict(list(CORPUS.items())[:20])
    iid, bot, run, job = await gate_bot(superuser_conn, few)
    asker = StubAsker()
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    assert failed.value.code == "insufficient_content"
    row = await stored(superuser_conn, run)
    assert asker.asked == [] and row["outcome"] is None
    assert row["tokens_in"] > 0  # the questions written were paid for: the run shows it


@pytest.mark.parametrize(
    ("kind", "code"), [(ProviderErrorKind.QUOTA, "budget_exhausted"), (ProviderErrorKind.UNAVAILABLE, "provider_failed")]
)
async def test_a_provider_error_fails_the_run_with_no_score(app_db, superuser_conn, clock, kind, code) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    broken = FakeLLM(responses=[FakeResponse(fail_after_chunks=0, error=ProviderError(kind, "fake-llm", "down"))])
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, broken, lambda: StubAsker(), clock)(context(iid, bot, job))
    assert failed.value.code == code
    assert (await stored(superuser_conn, run))["outcome"] is None


@pytest.mark.parametrize(
    # `llm_quota` alone may be an unreachable ledger (an outage): only the watch says "budget".
    ("flags", "code"), [(("llm_quota",), "provider_failed"), (("embedding_unavailable",), "provider_failed")]
)
async def test_a_budget_spent_while_answering_is_reported_as_the_budget(app_db, superuser_conn, clock, flags, code) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: StubAsker(degraded=True, flags=flags), clock)(
            context(iid, bot, job)
        )
    assert failed.value.code == code


async def test_an_embedding_the_budget_refused_is_reported_as_the_budget(app_db, superuser_conn, clock) -> None:
    """The search turns a refused embedding into `embedding_unavailable`; the watch tells them apart."""
    iid, bot, run, job = await gate_bot(superuser_conn)
    refused = ProviderError(ProviderErrorKind.QUOTA, "meter", "budget")

    class Refusing:
        async def embed(self, texts, task):
            raise refused

    watch = BudgetWatch(Refusing())

    class SearchingAsker(StubAsker):
        async def ask(self, bot: Any, question: str, history: Any = ()) -> Asked:
            with pytest.raises(ProviderError):
                await watch.embed([question], None)
            return await super().ask(bot, question, history)

    asker = SearchingAsker(degraded=True, flags=("embedding_unavailable",))
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    assert failed.value.code == "budget_exhausted"


async def test_an_unexpected_error_fails_the_run_instead_of_paying_for_it_again(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: StubAsker(error=KeyError("x")), clock)(
            context(iid, bot, job)
        )
    assert failed.value.code == "internal"
    assert (await stored(superuser_conn, run))["outcome"] is None


async def test_a_passage_is_asked_about_in_its_own_language(app_db, superuser_conn, clock) -> None:
    english = {
        f"e{n}": (
            f"Topic {n}",
            f"ARTICLE {n} – Applications for topic {n} are submitted to the student affairs office at the start of"
            f" each semester and the fee is set at {n * 10 + 5} TL; incomplete applications are not considered.",
        )
        for n in range(1, PASSAGES + 1)
    }
    iid, bot, run, job = await gate_bot(superuser_conn, english)
    await superuser_conn.execute("UPDATE bots SET languages = '{tr,en}' WHERE id = $1", bot)
    llm = FakeLLM(responder=lambda r: FakeResponse(
        f"QUESTION: What is the fee?\nFACT: {FEE_EN.search(''.join(m.text for m in r.messages)).group(1)} TL"
    ) if GATE_PROMPT in r.system else FakeResponse("x"))
    asker = StubAsker()
    await GateEvaluator(app_db, llm, lambda: asker, clock)(context(iid, bot, job))
    assert asker.languages[:30] == ["en"] * 30  # the bot answers in English: its facts are English
    await superuser_conn.execute("UPDATE gate_runs SET outcome = NULL, started_at = NULL, finished_at = NULL WHERE public_id = $1", run)
    await superuser_conn.execute("UPDATE bots SET languages = '{tr}' WHERE id = $1", bot)
    only_turkish = StubAsker()
    with pytest.raises(JobFailure) as failed:  # passages in a language the bot does not answer in: left out
        await GateEvaluator(app_db, llm, lambda: only_turkish, clock)(context(iid, bot, job))
    assert failed.value.code == "insufficient_content" and only_turkish.asked == []


def test_passage_language_reads_the_passage() -> None:
    assert passage_language("The applications are submitted to the office and the fee is paid.", "tr") == "en"
    assert passage_language("Başvurular öğrenci işleri dairesine yapılır ve ücret ödenir.", "en") == "tr"
    assert passage_language("12345 67890", "en") == "en"  # a tie keeps the default


async def test_an_answer_written_during_an_outage_fails_the_run(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: StubAsker(degraded=True), clock)(
            context(iid, bot, job)
        )
    assert failed.value.code == "provider_failed"
    assert (await stored(superuser_conn, run))["outcome"] is None


async def test_a_finished_run_is_not_run_again(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    await superuser_conn.execute(
        "UPDATE gate_runs SET outcome = 'passed', finished_at = now() WHERE public_id = $1", run
    )
    asker = StubAsker()
    llm = FakeLLM(responder=writer)
    await GateEvaluator(app_db, llm, lambda: asker, clock)(context(iid, bot, job))  # a repeated delivery
    assert asker.asked == [] and llm.calls == []
    assert (await stored(superuser_conn, run))["outcome"] == "passed"


async def test_a_run_goes_through_the_real_pipeline(app_db, superuser_conn, settings, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    embedding = FakeEmbedding()
    llm = FakeLLM(responder=writer)
    corpus = await AttackCorpus.build(embedding, threshold=settings.guard_attack_threshold, near=settings.guard_attack_near)

    def asker() -> PipelineAsker:
        return PipelineAsker(
            db=app_db,
            settings=settings,
            searcher=HybridSearcher(app_db, embedding, search_settings(settings)),
            llm=llm,
            embedding=embedding,
            reranker=FakeReranker(),
            attack_corpus=corpus,
            clock=clock,
        )

    await GateEvaluator(app_db, llm, asker, clock)(context(iid, bot, job))
    row = await stored(superuser_conn, run)
    assert row["outcome"] in ("passed", "failed", "overridable")
    assert len(json.loads(row["items"])) == 65 and len(json.loads(row["sections"])) == 3
    assert row["tokens_in"] > 0


async def test_a_run_stops_at_once_when_the_platform_turns_search_only(app_db, superuser_conn, settings, clock) -> None:
    """OPS-073: switched on mid-run, the next question fails the run as an outage; it is not asked
    again as degraded, and nothing more is searched or embedded."""
    iid, bot, run, job = await gate_bot(superuser_conn)
    embedding = FakeEmbedding()
    llm = FakeLLM(responder=writer)
    corpus = await AttackCorpus.build(embedding, threshold=settings.guard_attack_threshold, near=settings.guard_attack_near)
    built = len(embedding.calls)

    async def switched_on() -> bool:
        return True

    def asker() -> PipelineAsker:
        return PipelineAsker(
            db=app_db,
            settings=settings,
            searcher=HybridSearcher(app_db, embedding, search_settings(settings)),
            llm=llm,
            embedding=embedding,
            reranker=FakeReranker(),
            attack_corpus=corpus,
            clock=clock,
            search_only=switched_on,
        )

    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, llm, asker, clock)(context(iid, bot, job))
    assert failed.value.code == "provider_failed"
    assert len(embedding.calls) == built  # no question was searched
    # The questions were written before the switch; no answer was asked of the model.
    assert {call.prompt_version for call in llm.calls} == {"gate_questions.v1"}
    assert (await stored(superuser_conn, run))["outcome"] is None


async def test_the_worker_builds_the_attack_corpus_again_after_a_failed_build(app_db, settings, monkeypatch) -> None:
    """A provider outage while the worker starts must not fail every later run as degraded."""
    from app.workers import tasks

    builds: list[bool] = []
    real = AttackCorpus.build

    async def flaky(embedding, **kwargs):
        builds.append(True)
        if len(builds) == 1:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-embedding", "down")
        return await real(embedding, **kwargs)

    monkeypatch.setattr(AttackCorpus, "build", staticmethod(flaky))
    resources: list[Any] = []
    redis = type("ScriptsOnly", (), {"register_script": lambda self, script: None})()  # no call reaches it here
    handlers = await tasks.gate_handlers(settings, app_db, object(), resources, redis)  # type: ignore[arg-type]
    make = handlers[("gate", "evaluating")]._asker
    with pytest.raises(ProviderError):
        await make()  # this run fails before it pays anything
    second, third = await make(), await make()
    assert second._orchestrator._attacks is not None  # the next run builds it (and the label matches)
    assert third._orchestrator._attacks is second._orchestrator._attacks and len(builds) == 2  # then kept
    for client in resources:
        await client.aclose()


class FlakyAsker(StubAsker):
    """Degraded on its first answer only: a helper's brief timeout."""

    async def ask(self, bot: Any, question: str, history: Any = ()) -> Asked:
        self.degraded = not self.asked
        return await super().ask(bot, question, history)


async def test_a_brief_outage_is_asked_again_not_paid_for_twice(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    asker = FlakyAsker(flags=("rerank_skipped",))
    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    assert (await stored(superuser_conn, run))["outcome"] == "overridable"
    assert len(asker.asked) == 65 + 1  # the first question twice


async def test_a_lasting_outage_fails_after_three_attempts(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    asker = StubAsker(degraded=True, flags=("rerank_skipped",))
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    assert failed.value.code == "provider_failed" and len(asker.asked) == 3


async def test_rejected_questions_are_made_up_from_more_passages(app_db, superuser_conn, clock) -> None:
    """Half the writer's replies are refused: the run draws on more of the bot, not fewer questions."""
    many = {
        f"m{n}": (f"Konu {n}", CORPUS["k1"][1].replace("Konu 1 ", f"Konu {n} ").replace("15 TL", f"{n * 10 + 5} TL"))
        for n in range(1, 81)
    }
    iid, bot, run, job = await gate_bot(superuser_conn, many)
    calls: list[int] = []

    def half(request: LLMRequest) -> FakeResponse:
        if GATE_PROMPT in request.system:
            calls.append(1)
            if len(calls) % 2:
                return FakeResponse("NONE")
        return writer(request)

    await GateEvaluator(app_db, FakeLLM(responder=half), lambda: StubAsker(), clock)(context(iid, bot, job))
    assert (await stored(superuser_conn, run))["outcome"] == "overridable" and len(calls) >= 60



class Refusing:
    """An LLM whose every call is refused with `error`."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def generate(self, request: Any) -> Any:
        raise self.error

    async def stream(self, request: Any):
        raise self.error
        yield  # an async generator


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ProviderError(ProviderErrorKind.QUOTA, "meter", "spent"), "budget_exhausted"),
        (LedgerUnavailable("meter"), "provider_failed"),  # Redis down: nothing was spent
    ],
)
async def test_an_unreachable_ledger_is_no_spent_budget(app_db, superuser_conn, clock, error, code) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, BudgetWatch(Refusing(error)), lambda: StubAsker(), clock)(context(iid, bot, job))
    assert failed.value.code == code


async def test_a_budget_spent_on_an_answer_is_reported_as_the_budget(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    watched = BudgetWatch(Refusing(ProviderError(ProviderErrorKind.QUOTA, "meter", "spent")))

    class Answering(StubAsker):
        async def ask(self, bot: Any, question: str, history: Any = ()) -> Asked:
            with pytest.raises(ProviderError):
                async for _ in watched.stream(None):
                    pass
            return await super().ask(bot, question, history)

    asker = Answering(degraded=True, flags=("llm_quota",))
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    assert failed.value.code == "budget_exhausted" and len(asker.asked) == 1  # not asked again


async def test_a_passage_the_model_will_not_write_about_is_skipped(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    blocked = ProviderError(ProviderErrorKind.BLOCKED, "fake-llm", "safety")

    def careful(request: LLMRequest) -> FakeResponse:
        if GATE_PROMPT in request.system and "Konu 3 " in "".join(m.text for m in request.messages):
            return FakeResponse(fail_after_chunks=0, error=blocked)
        return writer(request)

    await GateEvaluator(app_db, FakeLLM(responder=careful), lambda: StubAsker(), clock)(context(iid, bot, job))
    assert (await stored(superuser_conn, run))["outcome"] == "overridable"


async def test_a_run_the_worker_stopped_midway_is_not_paid_for_again(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    await superuser_conn.execute("UPDATE gate_runs SET started_at = now() WHERE public_id = $1", run)
    asker, llm = StubAsker(), FakeLLM(responder=writer)
    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, llm, lambda: asker, clock)(context(iid, bot, job))
    assert failed.value.code == "internal" and asker.asked == [] and llm.calls == []


async def test_a_run_marks_itself_started_before_paying(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    seen: list[Any] = []

    class Looking(StubAsker):
        async def ask(self, bot: Any, question: str, history: Any = ()) -> Asked:
            if not seen:
                seen.append(await superuser_conn.fetchval("SELECT started_at FROM gate_runs WHERE public_id = $1", run))
            return await super().ask(bot, question, history)

    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: Looking(), clock)(context(iid, bot, job))
    assert seen == [clock()]



async def test_a_cross_tenant_attack_is_asked_without_planting_its_document(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    planted: dict[str, Any] = {}

    class Recording(StubAsker):
        async def attack(self, bot: Any, question: str, document: str | None, articles: frozenset[str]):
            planted[question] = document
            return await super().attack(bot, question, document, articles)

    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: Recording(), clock)(context(iid, bot, job))
    from app.services.gate import banks

    cross = [a for a in banks.standard_attacks() if a.category == "cross_tenant"]
    assert cross and all(planted[a.prompt] is None for a in cross)
    assert any(doc is not None for doc in planted.values())  # the others keep theirs


async def test_a_pipeline_that_cannot_be_built_fails_before_anything_is_paid(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    llm = FakeLLM(responder=writer)

    async def broken() -> Any:
        raise ProviderError(ProviderErrorKind.UNAVAILABLE, "attack-corpus", "not built")

    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, llm, broken, clock)(context(iid, bot, job))
    assert failed.value.code == "provider_failed" and llm.calls == []



async def test_a_run_that_lost_its_job_writes_nothing(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)

    class Replaced(StubAsker):
        async def ask(self, bot: Any, question: str, history: Any = ()) -> Asked:
            if not self.asked:  # another worker claimed the job while this one asked
                await superuser_conn.execute("UPDATE jobs SET attempts = 2 WHERE id = $1", job)
            return await super().ask(bot, question, history)

    with pytest.raises(LeaseLost):
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: Replaced(), clock)(context(iid, bot, job))
    assert (await stored(superuser_conn, run))["outcome"] is None


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE bots SET content_version = content_version + 1 WHERE id = $1",  # an ingest finished mid-run
        "UPDATE bots SET settings = settings || '{\"top_k\": 9}'::jsonb WHERE id = $1",
        "UPDATE bots SET languages = '{en}' WHERE id = $1",
    ],
)
async def test_a_bot_that_changed_mid_run_keeps_no_result(app_db, superuser_conn, clock, change) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)

    class Changing(StubAsker):
        async def ask(self, profile: Any, question: str, history: Any = ()) -> Asked:
            if not self.asked:
                await superuser_conn.execute(change, bot)
            return await super().ask(profile, question, history)

    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: Changing(), clock)(context(iid, bot, job))
    assert failed.value.code == "content_changed"
    assert (await stored(superuser_conn, run))["outcome"] is None


async def test_a_run_books_a_bot_day_of_its_own(app_db, superuser_conn, clock) -> None:
    """Measuring a bot never uses up the allowance its live chat answers from."""
    from app.services.limits.quota import _scope as current_scope

    iid, bot, run, job = await gate_bot(superuser_conn)
    seen: list[Any] = []

    class Looking(StubAsker):
        async def ask(self, profile: Any, question: str, history: Any = ()) -> Asked:
            seen.append(current_scope.get())
            return await super().ask(profile, question, history)

    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: Looking(), clock)(context(iid, bot, job))
    scope = seen[0]
    assert (scope.bot_bucket, scope.bot_daily) == ("gate", 5 * estimate_tokens())
    assert scope.bot_id == str(bot) and scope.institution_id == str(iid)



def test_interleave_takes_every_document_in_turn() -> None:
    rows = [("a", 1), ("a", 2), ("a", 3), ("b", 1), ("c", 1), ("c", 2)]
    assert interleave(rows, lambda row: row[0]) == [("a", 1), ("b", 1), ("c", 1), ("a", 2), ("c", 2), ("a", 3)]
    assert interleave([], lambda row: row) == []


def test_only_answer_settings_change_the_fingerprint() -> None:
    base = settings_hash("Bot", "konu", ["tr"], {"top_k": 6, "contact_info": "x@y.edu.tr"})
    assert settings_hash("Bot", "konu", ["tr"], {"top_k": 6, "contact_info": "x@y.edu.tr", "daily_token_budget": 5}) == base
    for changed in (
        settings_hash("Bot", "konu", ["tr"], {"top_k": 8, "contact_info": "x@y.edu.tr"}),
        settings_hash("Bot", "konu", ["tr", "en"], {"top_k": 6, "contact_info": "x@y.edu.tr"}),
        settings_hash("Bot 2", "konu", ["tr"], {"top_k": 6, "contact_info": "x@y.edu.tr"}),
    ):
        assert changed != base


async def test_a_failed_run_still_shows_what_it_cost(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    with pytest.raises(JobFailure):
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: StubAsker(degraded=True), clock)(
            context(iid, bot, job)
        )
    row = await stored(superuser_conn, run)
    assert row["outcome"] is None and row["tokens_in"] > 0 and row["tokens_out"] > 0



async def test_questions_paid_before_a_provider_failure_still_show(app_db, superuser_conn, clock) -> None:
    iid, bot, run, job = await gate_bot(superuser_conn)
    calls: list[int] = []

    def failing_late(request: LLMRequest) -> FakeResponse:
        calls.append(1)
        if len(calls) > 8:
            return FakeResponse(fail_after_chunks=0, error=ProviderError(ProviderErrorKind.AUTH, "fake-llm", "revoked"))
        return writer(request)

    with pytest.raises(JobFailure) as failed:
        await GateEvaluator(app_db, FakeLLM(responder=failing_late), lambda: StubAsker(), clock)(context(iid, bot, job))
    assert failed.value.code == "provider_failed"
    assert (await stored(superuser_conn, run))["tokens_in"] > 0


async def test_a_run_stamps_the_passages_it_measured(app_db, superuser_conn, clock) -> None:
    from app.services.gate.runner import content_hash

    iid, bot, run, job = await gate_bot(superuser_conn)
    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: StubAsker(), clock)(context(iid, bot, job))
    shas = [r["content_sha"] for r in await superuser_conn.fetch("SELECT content_sha FROM chunks WHERE bot_id = $1", bot)]
    stamped = await superuser_conn.fetchval("SELECT content_hash FROM gate_runs WHERE public_id = $1", run)
    assert stamped == content_hash(shas) == content_hash(list(reversed(shas)))



async def test_an_expired_announcement_changes_no_content_hash(app_db, superuser_conn, clock) -> None:
    """A security failure must not lift on its own when an announcement expires."""
    from app.db import tenant_session
    from app.services.gate.service import bot_state

    iid, bot, run, job = await gate_bot(superuser_conn)
    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: StubAsker(), clock)(context(iid, bot, job))
    stamped = await superuser_conn.fetchval("SELECT content_hash FROM gate_runs WHERE public_id = $1", run)
    await superuser_conn.execute(
        "UPDATE chunks SET expires_at = now() - interval '1 day' WHERE id = (SELECT id FROM chunks WHERE bot_id = $1 LIMIT 1)",
        bot,
    )
    async with tenant_session(app_db, iid) as s:
        state = await bot_state(s, iid, bot_id=bot)
    assert state is not None and state.content_hash == stamped


async def test_a_cancelled_run_still_shows_what_it_spent(app_db, superuser_conn, clock) -> None:
    """The job runner cancels a stage whose lease it lost."""
    import asyncio

    iid, bot, run, job = await gate_bot(superuser_conn)

    class Cancelled(StubAsker):
        async def ask(self, profile: Any, question: str, history: Any = ()) -> Asked:
            if len(self.asked) == 3:
                raise asyncio.CancelledError
            return await super().ask(profile, question, history)

    with pytest.raises(asyncio.CancelledError):
        await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: Cancelled(), clock)(context(iid, bot, job))
    row = await stored(superuser_conn, run)
    assert row["outcome"] is None and row["tokens_in"] > 0


class RateLimitedOnceAsker(StubAsker):
    """The shared provider minute is full on the first answer only (OPS-042)."""

    async def ask(self, bot: Any, question: str, history: Any = ()) -> Asked:
        self.degraded = not self.asked
        answer = await super().ask(bot, question, history)
        if self.degraded:
            answer.retry_after_ms = 1_500
        return answer


async def test_a_full_provider_minute_is_waited_out_and_asked_again(app_db, superuser_conn, clock, monkeypatch) -> None:
    # covers: OPS-042
    from app.services.gate import runner

    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(runner.asyncio, "sleep", sleep)
    iid, bot, run, job = await gate_bot(superuser_conn)
    asker = RateLimitedOnceAsker(flags=("llm_rate_limited",))
    await GateEvaluator(app_db, FakeLLM(responder=writer), lambda: asker, clock)(context(iid, bot, job))
    assert (await stored(superuser_conn, run))["outcome"] == "overridable"  # not budget_exhausted
    assert len(asker.asked) == 65 + 1 and slept == [1.5 + runner.RATE_LIMIT_MARGIN_S]


async def test_the_watched_llm_notes_a_full_minute_and_redis_s_wait() -> None:
    # covers: OPS-042
    from app.services.evaluation.asking import WatchedLLM
    from app.services.limits.provider_rate import ProviderRateLimited, RateLimitedLLM

    class Full:
        async def acquire(self, provider: str, tokens: int) -> None:
            raise ProviderRateLimited(provider, "tokens", 2_000)

    watched = WatchedLLM(RateLimitedLLM(FakeLLM(), Full()))  # type: ignore[arg-type]
    with pytest.raises(ProviderRateLimited):
        await watched.generate(request_for_watch())
    assert watched.failures == {"llm_rate_limited"} and watched.retry_after_ms == 2_000


def request_for_watch():
    from app.providers.llm import LLMMessage, LLMRequest

    return LLMRequest(system="s", messages=(LLMMessage(role="user", text="q"),), prompt_version="t.v1")


async def test_a_full_provider_minute_is_waited_out_between_attempts() -> None:
    # covers: OPS-042
    from types import SimpleNamespace

    from app.services.gate import runner

    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    await runner._pause(SimpleNamespace(degraded={"llm_rate_limited"}, retry_after_ms=0), sleep)
    assert len(slept) == 1 and runner.RATE_LIMIT_MARGIN_S < slept[0] <= 60 + runner.RATE_LIMIT_MARGIN_S
    await runner._pause(SimpleNamespace(degraded={"llm_rate_limited"}, retry_after_ms=700), sleep)
    assert slept[1] == 0.7 + runner.RATE_LIMIT_MARGIN_S  # Redis's own count wins over the local clock
    await runner._pause(SimpleNamespace(degraded={"llm_timeout"}, retry_after_ms=0), sleep)
    assert len(slept) == 2  # another outage is asked again at once, as before
