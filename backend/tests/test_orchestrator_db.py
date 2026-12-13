# covers: RAG-001, RAG-070, RAG-093
"""The orchestrator against Postgres: the cache answers the second identical question without
the LLM, a content change sends it to the LLM again, and the trace row holds the model
parameters and no text."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime

from app.config import Settings
from app.db import tenant_session
from app.providers.fakes import FakeEmbedding, FakeLLM, FakeResponse
from app.services.rag.grounding import Completed
from app.services.rag.orchestrator import Ask, BotProfile, Cached, Done, Orchestrator, OrchestratorSettings, write_trace
from tests.content_seed import public, seed_content
from tests.test_orchestrator import GOOD, HARC, YURT, FakeSearcher

NOW = datetime.now(UTC)


async def ask(orch, bot):
    events = [e async for e in orch.answer(bot, Ask("Harç ücreti ne kadar?"), now=NOW)]
    assert isinstance(events[-1], Done)
    return events[:-1], events[-1].trace


async def test_the_second_identical_question_is_a_cache_hit(app_db, superuser_conn) -> None:
    from tests.test_content_model import institution

    iid = await institution(superuser_conn, "orch")
    seeded = await seed_content(superuser_conn, iid, "Orch")
    bot = BotProfile(iid, seeded.bot, "Örnek Üniversitesi", "Öğrenci İşleri", "", 1, {})
    llm = FakeLLM([FakeResponse(GOOD)])
    vector = FakeEmbedding().vector("Harç ücreti ne kadar?")
    orch = Orchestrator(
        db=app_db,
        settings=Settings(_env_file=None),
        searcher=FakeSearcher(vector=vector),
        llm=llm,
        embedding=FakeEmbedding(),
        config=OrchestratorSettings(),
    )
    first, trace = await ask(orch, bot)
    assert isinstance(first[-1], Completed) and "cache_stored" in trace.flags and not trace.cache_hit
    second, trace = await ask(orch, bot)
    assert second == [Cached(GOOD, [dataclasses.asdict(c) for c in first[-1].citations])]
    assert trace.cache_hit and trace.pipeline_j == "j0" and len(llm.calls) == 1
    # A content change: the bot's content_version moves and the cache key with it (RAG-072).
    third, trace = await ask(orch, dataclasses.replace(bot, content_version=2))
    assert isinstance(third[-1], Completed) and len(llm.calls) == 2


async def test_a_follow_up_answer_is_not_cached(app_db, superuser_conn) -> None:
    from app.services.rag.condense import Turn
    from tests.test_content_model import institution

    iid = await institution(superuser_conn, "orch2")
    seeded = await seed_content(superuser_conn, iid, "Orch2")
    bot = BotProfile(iid, seeded.bot, "Örnek Üniversitesi", "Öğrenci İşleri", "", 1, {})

    def responder(request):
        return FakeResponse("Harç ücreti ne kadar?" if "standalone question" in request.system else GOOD)

    orch = Orchestrator(
        db=app_db, settings=Settings(_env_file=None), searcher=FakeSearcher(), llm=FakeLLM(responder=responder),
        embedding=FakeEmbedding(), config=OrchestratorSettings(),
    )
    history = (Turn("Yurt başvurusu ne zaman?", "Eylül'de [S1]."),)
    events = [e async for e in orch.answer(bot, Ask("Peki harç?", history=history), now=NOW)]
    trace = events[-1].trace
    assert isinstance(events[-2], Completed) and "condensed" in trace.flags and "cache_stored" not in trace.flags


async def test_the_trace_row_holds_timings_and_model_parameters(app_db, superuser_conn) -> None:
    from tests.test_content_model import institution

    iid = await institution(superuser_conn, "orch3")
    seeded = await seed_content(superuser_conn, iid, "Orch3")
    bot = BotProfile(iid, seeded.bot, "Örnek Üniversitesi", "Öğrenci İşleri", "", 1, {})
    orch = Orchestrator(
        db=app_db, settings=Settings(_env_file=None), searcher=FakeSearcher([HARC, YURT]), llm=FakeLLM([FakeResponse(GOOD)]),
        embedding=None, config=OrchestratorSettings(cache_enabled=False),
    )
    _, trace = await ask(orch, bot)
    conversation, message = uuid.uuid4(), uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO conversations (id, public_id, institution_id, bot_id, channel, anon_subject_hash, expires_at)"
        " VALUES ($1, $2, $3, $4, 'widget', $5, now() + interval '1 day')",
        conversation, public("cnv"), iid, seeded.bot, "a" * 64,
    )
    await superuser_conn.execute(
        "INSERT INTO messages (id, public_id, conversation_id, institution_id, bot_id, role, text_masked)"
        " VALUES ($1, $2, $3, $4, $5, 'assistant', 'x')",
        message, public("msg"), conversation, iid, seeded.bot,
    )
    async with tenant_session(app_db, iid) as session:
        trace_id = await write_trace(session, trace, message_id=message, institution_id=iid, bot_id=seeded.bot)
    row = await superuser_conn.fetchrow("SELECT * FROM query_traces WHERE id = $1", trace_id)
    assert row["pipeline_j"] == "j2" and row["model_id"] == "fake-llm-1" and row["ttft_ms"] is not None
    import json

    params = json.loads(row["model_params"]) if isinstance(row["model_params"], str) else row["model_params"]
    timings = json.loads(row["timings_ms"]) if isinstance(row["timings_ms"], str) else row["timings_ms"]
    assert params["max_output_tokens"] == 700 and {"prepare", "search", "first_sentence"} <= set(timings)
    assert "policy:default-v1" in row["flags"]
    stored = json.dumps([dict(row)[k] for k in ("retrieved", "rerank_scores", "timings_ms", "model_params")], default=str)
    assert "Harç" not in stored  # ids, scores and numbers only (SEC-031)


async def test_a_masked_question_and_an_announcement_bound_the_cache(app_db, superuser_conn) -> None:
    from datetime import timedelta

    from tests.test_content_model import institution

    iid = await institution(superuser_conn, "orch4")
    seeded = await seed_content(superuser_conn, iid, "Orch4")
    bot = BotProfile(iid, seeded.bot, "Örnek Üniversitesi", "Öğrenci İşleri", "", 1, {})

    def make(candidates):
        return Orchestrator(
            db=app_db, settings=Settings(_env_file=None), searcher=FakeSearcher(candidates), llm=FakeLLM([FakeResponse(GOOD)]),
            embedding=FakeEmbedding(), config=OrchestratorSettings(),
        )

    events = [e async for e in make([HARC, YURT]).answer(bot, Ask("Harç ücreti ne kadar?", pii_found=True), now=NOW)]
    assert isinstance(events[-2], Completed) and "cache_stored" not in events[-1].trace.flags  # RAG-071
    ends = NOW + timedelta(days=2)
    duyuru = dataclasses.replace(HARC, is_announcement=True, expires_at=ends)
    events = [e async for e in make([duyuru, YURT]).answer(bot, Ask("Harç ücreti ne kadar?"), now=NOW)]
    assert "cache_stored" in events[-1].trace.flags
    # The seeded canary row is the bot's other cache row; ours is the one written at NOW.
    stored = await superuser_conn.fetchval(
        "SELECT expires_at FROM answer_cache WHERE bot_id = $1 AND created_at = $2", seeded.bot, NOW
    )
    assert stored == ends  # leaves the cache when its source leaves search
