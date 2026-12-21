# covers: EVL-040, EVL-064
"""The evaluation pipeline (eval/pipeline_wiring.py) against Postgres: it loads an institution's
bots by slug with the article numbers of their chunks, and answers a golden item through the
real search with fake providers. The eval package lives at the repository root."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

from tests.content_seed import public, sha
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
    loaded = await _bots(app_db, iid)
    bots, articles, languages = loaded.bots, loaded.articles, loaded.languages
    assert loaded.windows == {}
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


# --- DOE levels (#168) -----------------------------------------------------------------------------

LEVELS = {"doe_run": 3, "doe_a": 1, "doe_b": 1, "doe_c": 1, "doe_d": -1, "doe_e": 1, "doe_f": -1}


async def _twin(conn, iid: uuid.UUID, of: uuid.UUID, *, status: str = "draft", same: bool = True) -> uuid.UUID:
    """A fixed-chunked draft twin of bot `of`, holding the same file unless `same` is False."""
    import json

    twin, _ = await seed_bot(conn, iid, CORPUS)
    slug = await conn.fetchval("SELECT slug FROM bots WHERE id = $1", of)
    await conn.execute(
        "UPDATE bots SET settings = $1::jsonb, status = $2 WHERE id = $3",
        json.dumps({"eval_twin_of": slug, "chunking_strategy": "fixed"}), status, twin,
    )
    if same:
        await conn.execute(
            "UPDATE document_versions SET sha256 = (SELECT sha256 FROM document_versions WHERE bot_id = $1) WHERE bot_id = $2",
            of, twin,
        )
    await conn.execute(
        "UPDATE chunks SET article_no = CASE WHEN ordinal % 2 = 0 THEN '7' ELSE '8' END WHERE bot_id = $1", of
    )
    await conn.execute(
        "UPDATE chunks SET attrs = jsonb_build_object('kind', 'window', 'articles', jsonb_build_array('7', '8')) WHERE bot_id = $1",
        twin,
    )
    await conn.execute("UPDATE bots SET name = 'twin-copy', languages = '{en}' WHERE id = $1", twin)
    return twin


async def test_a_doe_run_at_a_minus_asks_the_fixed_twin_under_the_bots_slug(app_db, superuser_conn) -> None:
    from eval import levels

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    slug = await superuser_conn.fetchval("SELECT slug FROM bots WHERE id = $1", bot)
    twin = await _twin(superuser_conn, iid, bot)
    minus = await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))
    assert list(minus.bots) == [slug] and minus.bots[slug].bot_id == twin
    assert minus.bots[slug].settings == {"top_k": 4}  # the original's settings, not the twin's
    assert minus.bots[slug].bot_name == "Öğrenci İşleri" and minus.languages[slug] == ("tr",)
    assert set(minus.windows.values()) == {("7", "8")} and {"7", "8"} <= minus.articles[slug]
    plus = await _bots(app_db, iid, levels.parse(LEVELS))
    assert list(plus.bots) == [slug] and plus.bots[slug].bot_id == bot  # the twin is never a level itself
    assert plus.windows == {}
    product = await _bots(app_db, iid)
    assert len(product.bots) == 2 and "top_k" not in product.bots[slug].settings


@pytest.mark.parametrize(("status", "same", "message"), [
    ("published", True, "draft bot chunked fixed"),
    ("draft", False, "same files"),
])
async def test_a_twin_that_is_live_or_holds_other_files_stops_the_run(app_db, superuser_conn, status, same, message) -> None:
    from eval import levels

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    await _twin(superuser_conn, iid, bot, status=status, same=same)
    with pytest.raises(RunError, match=message):
        await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))


async def test_a_bot_without_a_twin_is_not_asked_at_a_minus(app_db, superuser_conn) -> None:
    from eval import levels

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    await seed_bot(superuser_conn, iid, CORPUS)
    with pytest.raises(RunError, match="no bots at the run's levels"):
        await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))


async def test_a_doe_run_sets_every_level_it_reports(app_db, superuser_conn, settings) -> None:
    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    slug = await superuser_conn.fetchval("SELECT slug FROM bots WHERE id = $1", bot)
    parameters = {"institution_id": str(iid), **LEVELS, "doe_b": -1, "doe_c": -1, "doe_f": 1}
    system, close = await wire(iid, slug, parameters, settings=settings, db=app_db)
    try:
        search = system._orchestrator._searcher.config
        assert (search.text_arm, search.folded_arm) == (False, False)
        assert system._orchestrator._reranker is None
        assert system._orchestrator._config.answer_prompt_version == 2
        assert system._orchestrator._config.cache_enabled is False
        described = system.describe()
        assert described["prompts"]["answer"] == 2
        assert described["doe"]["search_arms"] == ["vector"] and described["doe"]["top_k"] == 4
        answer = await system._ask(system._profile(slug), "Bütünleme sınavına kimler girebilir?", ())
        if answer.prompt is not None:
            assert answer.prompt.request.prompt_version.startswith("answer.v2")
    finally:
        await close()


async def test_marking_a_twin_sets_its_strategy_and_refuses_what_could_not_be_one(app_db, superuser_conn) -> None:
    import json

    from eval.twin import mark

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    slug = await superuser_conn.fetchval("SELECT slug FROM bots WHERE id = $1", bot)
    empty = uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO bots (id, public_id, institution_id, name, slug, settings) VALUES ($1, $2, $3, 'Twin', 'twin-512', $4::jsonb)",
        empty, public("bot"), iid, json.dumps({"contact_info": "x@ornek.edu.tr"}),
    )
    with pytest.raises(RunError, match="own twin"):
        await mark(app_db, iid, slug, slug)
    with pytest.raises(RunError, match="must exist"):
        await mark(app_db, uuid.uuid4(), "twin-512", slug)  # another institution sees neither (RLS)
    with pytest.raises(RunError, match="already holds documents"):
        await mark(app_db, iid, slug, "twin-512")  # the bot with files cannot become the twin
    assert await mark(app_db, iid, "twin-512", slug) == empty
    settings = json.loads(await superuser_conn.fetchval("SELECT settings::text FROM bots WHERE id = $1", empty))
    assert settings == {"contact_info": "x@ornek.edu.tr", "chunking_strategy": "fixed", "eval_twin_of": slug}
    with pytest.raises(RunError, match="not chunked by article"):
        await mark(app_db, iid, slug, "twin-512")  # a twin is never the +1 level
    await superuser_conn.execute("UPDATE bots SET status = 'published' WHERE id = $1", empty)
    await superuser_conn.execute("UPDATE bots SET settings = '{}'::jsonb WHERE id = $1", empty)
    with pytest.raises(RunError, match="not a draft"):
        await mark(app_db, iid, "twin-512", slug)


@pytest.mark.parametrize(("change", "message"), [
    ("DELETE FROM chunks WHERE bot_id = $1", "not ingested the same documents"),
    ("UPDATE chunks SET attrs = '{\"kind\": \"article\"}'::jsonb WHERE bot_id = $1 AND ordinal = 0", "not fixed windows"),
    ("UPDATE chunks SET attrs = '{\"kind\": \"window\"}'::jsonb WHERE bot_id = $1", "does not name the original's articles"),
])
async def test_a_twin_not_ingested_as_fixed_windows_stops_the_run(app_db, superuser_conn, change, message) -> None:
    """Files uploaded before the twin was chunked fixed, an ingestion still queued, or windows
    from before they recorded their articles: A -1 would not be what the run reports."""
    from eval import levels

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    twin = await _twin(superuser_conn, iid, bot)
    await superuser_conn.execute(change, twin)
    with pytest.raises(RunError, match=message):
        await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))


async def test_a_twin_flagged_for_review_is_named_as_such(app_db, superuser_conn) -> None:
    """An inactive window still counts as ingested while its article is found elsewhere; one
    waiting for the injection review stops the run with what to do."""
    from eval import levels

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    twin = await _twin(superuser_conn, iid, bot)
    await superuser_conn.execute("UPDATE chunks SET is_active = false WHERE bot_id = $1 AND ordinal = 0", twin)
    await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))
    await superuser_conn.execute("UPDATE chunks SET review_status = 'pending' WHERE bot_id = $1 AND ordinal = 0", twin)
    with pytest.raises(RunError, match="waiting for the injection review"):
        await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))


@pytest.mark.parametrize(("change", "on", "message"), [
    ("UPDATE chunks SET review_status = 'rejected', is_active = false WHERE bot_id = $1 AND ordinal = 0", "original", "never approve them"),
    ("UPDATE chunks SET review_status = 'rejected', is_active = false WHERE bot_id = $1 AND ordinal = 0", "twin", "never approve them"),
    ("UPDATE chunks SET is_active = false WHERE bot_id = $1", "twin", "search finds other"),
    ("UPDATE chunks SET expires_at = now() - interval '1 day' WHERE bot_id = $1", "original", "search finds other"),
])
async def test_a_twin_search_cannot_find_the_same_in_stops_the_run(app_db, superuser_conn, change, on, message) -> None:
    """A source not yet active, an expired announcement, a rejected chunk on one side: one
    level would search text the other cannot."""
    from eval import levels

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    twin = await _twin(superuser_conn, iid, bot)
    await superuser_conn.execute(change, bot if on == "original" else twin)
    with pytest.raises(RunError, match=message):
        await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))


async def test_a_twin_without_the_originals_collections_stops_the_run(app_db, superuser_conn) -> None:
    from eval import levels

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    await _twin(superuser_conn, iid, bot)
    collection, source = uuid.uuid4(), uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO sources (id, public_id, institution_id, bot_id, kind, tier, title, status)"
        " VALUES ($1, $2, '00000000-0000-7000-8000-000000000001', NULL, 'file', 1, 'Ortak', 'active')",
        source, public("src"),
    )
    await superuser_conn.execute(
        "INSERT INTO collections (id, public_id, key, name, official_url, source_id) VALUES ($1, $2, $3, 'Ortak', $4, $5)",
        collection, public("col"), f"c-{collection.hex[:20]}", "https://example.org/law", source,
    )
    await superuser_conn.execute(
        "INSERT INTO bot_collections (institution_id, bot_id, collection_id) VALUES ($1, $2, $3)", iid, bot, collection
    )
    with pytest.raises(RunError, match="same collections"):
        await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))


async def test_rejected_text_stops_the_run_until_a_clean_version_replaces_it(app_db, superuser_conn) -> None:
    """A rejection is final and never approved for a run: the run goes on once a version of the
    document without the injected text is the current one in both bots."""
    from eval import levels

    iid = await _institution(superuser_conn, f"eval-{uuid.uuid4().hex[:8]}")
    bot, _ = await seed_bot(superuser_conn, iid, CORPUS)
    twin = await _twin(superuser_conn, iid, bot)
    await superuser_conn.execute(
        "UPDATE chunks SET review_status = 'rejected', is_active = false WHERE bot_id = $1 AND ordinal = 0", bot
    )
    await superuser_conn.execute(
        "UPDATE chunks SET review_status = 'rejected', is_active = false WHERE bot_id = $1 AND ordinal = 0", twin
    )
    with pytest.raises(RunError, match="upload a version of the document without the injected text"):
        await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))
    clean = sha(f"clean-{uuid.uuid4()}")
    for owner in (bot, twin):  # a clean version 2 in both: the rejected chunks stay with version 1
        old = await superuser_conn.fetchval("SELECT id FROM document_versions WHERE bot_id = $1", owner)
        new = uuid.uuid4()
        await superuser_conn.execute(
            "INSERT INTO document_versions (id, institution_id, document_id, bot_id, version_no, sha256, byte_size, status)"
            " SELECT $1, institution_id, document_id, bot_id, 2, $2, 10, 'ready' FROM document_versions WHERE id = $3",
            new, clean, old,
        )
        await superuser_conn.execute(
            "UPDATE chunks SET document_version_id = $1 WHERE document_version_id = $2 AND review_status <> 'rejected'", new, old
        )
        await superuser_conn.execute("UPDATE documents SET current_version_id = $1 WHERE bot_id = $2", new, owner)
    loaded = await _bots(app_db, iid, levels.parse({**LEVELS, "doe_a": -1}))
    assert loaded.bots[await superuser_conn.fetchval("SELECT slug FROM bots WHERE id = $1", bot)].bot_id == twin
