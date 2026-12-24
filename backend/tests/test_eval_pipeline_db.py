# covers: EVL-040
"""The evaluation pipeline (eval/pipeline_wiring.py) against Postgres: it loads an institution's
bots by slug with the article numbers of their chunks, and answers a golden item through the
real search with fake providers. The eval package lives at the repository root."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

from tests.content_seed import public
from tests.retrieval_set import CORPUS
from tests.test_retrieval_turkish import seed_bot

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import golden  # noqa: E402
from eval.pipeline_wiring import _bots, wire  # noqa: E402
from eval.run import RunError  # noqa: E402

pytestmark = [pytest.mark.db]


async def _institution(conn, slug: str) -> uuid.UUID:
    iid = uuid.uuid4()
    await conn.execute(
        "INSERT INTO institutions (id, public_id, name, slug, status) VALUES ($1, $2, 'Eval Üniversitesi', $3, 'active')",
        iid, public("inst"), slug,
    )
    return iid


async def test_the_bots_of_an_institution_load_by_slug(app_db, superuser_conn) -> None:
    slug = f"eval-{uuid.uuid4().hex[:8]}"
    iid = await _institution(superuser_conn, slug)
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    bot_slug = await superuser_conn.fetchval("SELECT slug FROM bots WHERE id = $1", bot)
    await superuser_conn.execute("UPDATE chunks SET article_no = split_part(split_part(text, ' ', 2), ' ', 1) WHERE bot_id = $1", bot)
    bots, articles, languages = await _bots(app_db, iid)
    assert languages[bot_slug][0] == bots[bot_slug].default_language
    assert list(bots) == [bot_slug] and bots[bot_slug].bot_id == bot and bots[bot_slug].institution_id == iid
    assert bots[bot_slug].institution_name == "Eval Üniversitesi"
    assert {"5", "12", "44"} <= articles[bot_slug]
    with pytest.raises(RunError, match="not found"):
        await _bots(app_db, uuid.uuid4())  # unseen from this scope: RLS
    empty = f"eval-{uuid.uuid4().hex[:8]}"
    empty_id = await _institution(superuser_conn, empty)
    with pytest.raises(RunError, match="no bots"):
        await _bots(app_db, empty_id)


async def test_a_golden_item_runs_through_the_real_search(app_db, superuser_conn, settings) -> None:
    slug = f"eval-{uuid.uuid4().hex[:8]}"
    iid = await _institution(superuser_conn, slug)
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    bot_slug = await superuser_conn.fetchval("SELECT slug FROM bots WHERE id = $1", bot)
    from app.services import http

    shared = await http.start_client([], 5.0, 1024)  # someone else's: it must outlive the run
    system, close = await wire(iid, bot_slug, {"institution_id": str(iid)}, settings=settings, db=app_db)
    assert system._orchestrator._config.cache_enabled is False  # never the tenant's answer cache
    try:
        item = golden.GoldenItem.model_validate(
            {
                "id": "q001", "bot": bot_slug, "lang": "tr", "class_i": "i1",
                "question": "Bütünleme sınavına kimler girebilir?", "answerable": True,
                "key_facts": [{"any_of": ["başarısız"]}],
                "expected_sources": [{"doc": "Lisans Yönetmeliği"}], "origin": "manual",
            }
        )
        result = await system.answer(item)
        assert result.retrieved and result.retrieved[0].doc == "Lisans Yönetmeliği"
        assert result.total_ms is not None and result.cache_hit is False
    finally:
        await close()
    assert app_db.engine.pool is not None  # a pool it was given stays open
    assert http._client is shared  # and so does an outbound client it did not start
    await http.close_client()


async def test_no_embedding_provider_is_refused_not_measured(app_db, settings, monkeypatch) -> None:
    """Without embeddings the chat sends every question down the safe pipeline: a run would
    measure a pipeline that never answers in production."""
    import eval.pipeline_wiring as wiring

    monkeypatch.setattr(wiring, "build_embedding", lambda settings, providers: None)
    with pytest.raises(RunError, match="no embedding provider"):
        await wire(uuid.uuid4(), None, {}, settings=settings, db=app_db)


async def test_a_long_run_on_one_bot_is_not_rate_limited(app_db, superuser_conn, settings) -> None:
    """A hundred and thirty questions in a row on one bot: past every per-minute limit of the chat."""
    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    bot_slug = await superuser_conn.fetchval("SELECT slug FROM bots WHERE id = $1", bot)
    system, close = await wire(iid, bot_slug, {}, settings=settings, db=app_db)
    try:
        for n in range(130):  # past both the per-bot share (30) and the process budget (120)
            answer = await system._ask(system._profile(bot_slug), f"Bütünleme sınavı {n} ne zaman?", ())
            assert "embedding_rate_limited" not in answer.trace.flags
    finally:
        await close()
