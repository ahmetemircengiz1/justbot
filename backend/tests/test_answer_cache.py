# covers: RAG-070, RAG-071, RAG-072, RAG-074
"""The semantic answer cache: scope, threshold, eligibility, expiry, tenant fences."""

from __future__ import annotations

import asyncio
import dataclasses
import math
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from app.config import Settings
from app.db import tenant_session
from app.services.rag.cache import (
    MAX_ANSWER_CHARS,
    PURGE_BATCH,
    CacheScope,
    CacheSettings,
    cache_settings,
    lookup,
    may_cache,
    purge_expired,
    store,
    usable_vector,
)
from tests.content_seed import seed_content

DIM = 768
NOW = datetime.now(UTC)
SETTINGS = CacheSettings()
CITES = [{"id": "S1", "title": "Staj Yönergesi", "snippet": "20 iş günü"}]


def unit(i: int) -> list[float]:
    v = [0.0] * DIM
    v[i] = 1.0
    return v


def toward(cos: float) -> list[float]:
    """A unit vector with the given cosine to unit(0)."""
    v = [0.0] * DIM
    v[0], v[1] = cos, math.sqrt(1 - cos * cos)
    return v


@pytest.mark.parametrize(("flags", "expected"), [
    ({}, True),
    ({"refused": True}, False),
    ({"grounded": False}, False),
    ({"truncated": True}, False),
    ({"pii_found": True}, False),
    ({"depends_on_history": True}, False),
])
def test_only_clean_answers_are_cached(flags, expected) -> None:
    base = {"refused": False, "grounded": True, "truncated": False, "pii_found": False, "depends_on_history": False}
    assert may_cache(**(base | flags)) is expected


def test_unusable_vectors_are_refused() -> None:
    assert usable_vector(unit(3)) == unit(3)
    assert usable_vector([0.0] * DIM) is None  # no direction
    assert usable_vector(unit(0)[:-1]) is None
    assert usable_vector([math.nan] + [0.1] * (DIM - 1)) is None
    assert usable_vector([math.inf] + [0.1] * (DIM - 1)) is None


def test_settings_come_from_the_config() -> None:
    settings = cache_settings(Settings(_env_file=None, semantic_cache_threshold=0.97, semantic_cache_ttl_days=3))
    assert settings == CacheSettings(0.97, timedelta(days=3))


@pytest.fixture
async def scopes(superuser_conn):
    from tests.test_content_model import institution

    a = await institution(superuser_conn, "a")
    b = await institution(superuser_conn, "b")
    bot_a = await seed_content(superuser_conn, a, "CacheA")
    bot_a2 = await seed_content(superuser_conn, a, "CacheA2")
    bot_b = await seed_content(superuser_conn, b, "CacheB")

    def scope(iid, bot):
        return CacheScope(iid, bot.bot, 3, "answer.v1", "full", "gemini-3-test-llm-001", "fake-embedding@768", "tr")

    return scope(a, bot_a), scope(a, bot_a2), scope(b, bot_b)


async def put(db, scope, vector, answer="Zorunlu staj 20 iş günüdür [S1].", now=NOW, settings=SETTINGS) -> bool:
    async with tenant_session(db, scope.institution_id) as s:
        return await store(s, scope, "Zorunlu staj kaç gün?", vector, answer, CITES, now, settings)


async def get(db, scope, vector, now=NOW, settings=SETTINGS):
    async with tenant_session(db, scope.institution_id) as s:
        return await lookup(s, scope, vector, now, settings)


async def test_the_same_question_hits_and_a_far_one_misses(app_db, scopes) -> None:
    a, _, _ = scopes
    assert await get(app_db, a, unit(0)) is None
    assert await put(app_db, a, unit(0))
    hit = await get(app_db, a, unit(0))
    assert hit is not None and hit.answer_text.startswith("Zorunlu staj") and hit.citations == CITES
    assert hit.similarity == pytest.approx(1.0) and hit.question_masked == "Zorunlu staj kaç gün?"
    assert await get(app_db, a, toward(0.96)) is not None
    assert await get(app_db, a, toward(0.94)) is None
    assert await get(app_db, a, unit(5)) is None


async def test_the_nearest_answer_in_the_scope_is_the_one_returned(app_db, scopes) -> None:
    a, _, _ = scopes
    await put(app_db, a, unit(5), answer="Uzak cevap [S1].")
    await put(app_db, a, unit(0), answer="Yakın cevap [S1].")
    await put(app_db, a, unit(7), answer="Diğer uzak cevap [S1].")
    hit = await get(app_db, a, toward(0.96))
    assert hit is not None and hit.answer_text == "Yakın cevap [S1]." and hit.similarity == pytest.approx(0.96, abs=1e-4)


async def test_the_threshold_is_inclusive_and_configurable(app_db, scopes) -> None:
    a, _, _ = scopes
    await put(app_db, a, unit(0))
    exact = (await get(app_db, a, toward(0.96))).similarity
    assert await get(app_db, a, toward(0.96), settings=CacheSettings(threshold=exact)) is not None  # equal is a hit
    assert await get(app_db, a, toward(0.95), settings=CacheSettings(threshold=0.9499)) is not None
    assert await get(app_db, a, toward(0.96), settings=CacheSettings(threshold=0.97)) is None


@pytest.mark.parametrize("field", ["content_version", "prompt_version", "pipeline", "model_id", "embedding_model", "lang"])
async def test_any_change_of_scope_misses(app_db, scopes, field) -> None:
    a, _, _ = scopes
    await put(app_db, a, unit(0))
    changed = dataclasses.replace(a, **{field: 4 if field == "content_version" else ("en" if field == "lang" else "x")})
    assert await get(app_db, changed, unit(0)) is None


async def test_no_cache_is_shared_across_bots_or_tenants(app_db, scopes) -> None:
    a, a2, b = scopes
    await put(app_db, a, unit(0))
    assert await get(app_db, a2, unit(0)) is None  # another bot of the same tenant
    assert await get(app_db, b, unit(0)) is None
    # B's session asking with A's scope sees nothing either (RLS), and cannot write into A.
    forged = dataclasses.replace(a, institution_id=b.institution_id)
    assert await get(app_db, forged, unit(0)) is None
    async with tenant_session(app_db, b.institution_id) as s:
        assert await lookup(s, a, unit(0), NOW, SETTINGS) is None
    with pytest.raises(Exception):  # the bot belongs to A: the composite key refuses it
        await put(app_db, forged, unit(1))


async def test_an_expired_answer_misses_and_is_purged(app_db, superuser_conn, scopes) -> None:
    a, _, _ = scopes
    await put(app_db, a, unit(0), now=NOW - timedelta(days=8))
    await put(app_db, a, unit(1))
    assert await get(app_db, a, unit(0)) is None
    assert await get(app_db, a, unit(1)) is not None
    gone = await purge_expired(app_db)
    assert gone >= 1
    left = await superuser_conn.fetch("SELECT expires_at FROM answer_cache WHERE bot_id = $1", a.bot_id)
    assert len(left) == 2 and all(r["expires_at"] > datetime.now(UTC) for r in left)  # ours and the seed's
    assert await purge_expired(app_db) == 0 and PURGE_BATCH > 0


async def test_answers_that_do_not_fit_are_not_stored(app_db, scopes) -> None:
    a, _, _ = scopes
    assert not await put(app_db, a, unit(0), answer="x" * (MAX_ANSWER_CHARS + 1))
    assert not await put(app_db, a, [0.0] * DIM)
    assert not await put(app_db, a, unit(0), answer="   ")
    assert await get(app_db, a, unit(0)) is None


async def test_the_app_role_cannot_change_or_delete_cached_answers(app_db, scopes) -> None:
    a, _, _ = scopes
    await put(app_db, a, unit(0))
    from sqlalchemy import text

    for statement in ("UPDATE answer_cache SET answer_text = 'x'", "DELETE FROM answer_cache"):
        with pytest.raises(Exception) as caught:
            async with tenant_session(app_db, a.institution_id) as s:
                await s.execute(text(statement))
        assert isinstance(caught.value.orig.__cause__, asyncpg.InsufficientPrivilegeError)


async def test_a_bots_cache_goes_with_the_bot(superuser_conn, app_db, scopes) -> None:
    a, _, _ = scopes
    await put(app_db, a, unit(0))
    await superuser_conn.execute("DELETE FROM bots WHERE id = $1", a.bot_id)
    assert await superuser_conn.fetchval("SELECT count(*) FROM answer_cache WHERE bot_id = $1 AND question_masked NOT LIKE '%canary%'", a.bot_id) == 0
    assert uuid.UUID(str(a.bot_id))


# --- review round 1 -----------------------------------------------------------------------------


async def test_a_close_answer_already_kept_is_not_stored_again(app_db, superuser_conn, scopes) -> None:
    a, a2, _ = scopes
    assert await put(app_db, a, unit(0))
    assert not await put(app_db, a, unit(0), answer="Aynı soru, ikinci cevap [S1].")
    assert not await put(app_db, a, toward(0.96))
    assert await put(app_db, a, unit(5))  # a far question is new
    assert await put(app_db, a2, unit(0))  # another scope is new
    count = await superuser_conn.fetchval("SELECT count(*) FROM answer_cache WHERE bot_id = $1 AND question_masked NOT LIKE '%canary%'", a.bot_id)
    assert count == 2


async def test_a_burst_of_the_same_question_keeps_one_row(app_db, superuser_conn, scopes) -> None:
    a, _, _ = scopes
    results = await asyncio.gather(*(put(app_db, a, unit(0)) for _ in range(6)))
    assert sorted(results) == [False] * 5 + [True]
    count = await superuser_conn.fetchval("SELECT count(*) FROM answer_cache WHERE bot_id = $1 AND question_masked NOT LIKE '%canary%'", a.bot_id)
    assert count == 1


async def test_an_answer_leaves_with_its_announcement(app_db, superuser_conn, scopes) -> None:
    a, _, _ = scopes
    soon = NOW + timedelta(days=2)
    async with tenant_session(app_db, a.institution_id) as s:
        assert await store(s, a, "Duyuru ne zaman?", unit(0), "Yarın [S1].", CITES, NOW, SETTINGS, not_after=soon)
        assert not await store(s, a, "Eski duyuru?", unit(3), "Dün [S1].", CITES, NOW, SETTINGS, not_after=NOW)
        assert await store(s, a, "Uzak?", unit(4), "Uzak [S1].", CITES, NOW, SETTINGS, not_after=NOW + timedelta(days=30))
    rows = await superuser_conn.fetch(
        "SELECT question_masked, expires_at FROM answer_cache WHERE bot_id = $1 AND question_masked NOT LIKE '%canary%' ORDER BY expires_at", a.bot_id
    )
    assert [(r["question_masked"], r["expires_at"]) for r in rows] == [
        ("Duyuru ne zaman?", soon),
        ("Uzak?", NOW + SETTINGS.ttl),  # never past the TTL
    ]
    assert await get(app_db, a, unit(0), now=soon) is None


@pytest.mark.parametrize(
    "change",
    [{"lang": "de"}, {"model_id": "m" * 81}, {"prompt_version": "p" * 41}, {"pipeline": "x" * 17},
     {"embedding_model": ""}, {"content_version": -1}, {"model_id": "a\x00b"}],
)
async def test_a_scope_that_does_not_fit_is_skipped_not_raised(app_db, scopes, change) -> None:
    a, _, _ = scopes
    assert not await put(app_db, dataclasses.replace(a, **change), unit(0))
    assert await put(app_db, a, unit(0))  # the transaction was not aborted; the table still takes rows


async def test_a_nul_byte_in_the_text_is_skipped(app_db, scopes) -> None:
    a, _, _ = scopes
    assert not await put(app_db, a, unit(0), answer="Cevap\x00 [S1].")



async def test_a_scope_exactly_at_the_column_widths_is_stored(app_db, scopes) -> None:
    a, _, _ = scopes
    wide = dataclasses.replace(a, model_id="m" * 80, prompt_version="p" * 40, pipeline="x" * 16, embedding_model="e" * 80)
    assert await put(app_db, wide, unit(0))
    assert await get(app_db, wide, unit(0)) is not None


@pytest.mark.parametrize(
    "citations",
    [
        [{"id": "S1", "snippet": "PDF\x00metni"}],
        [{"id": "S1", "published": datetime(2026, 1, 1, tzinfo=UTC)}],
        [{"id": "S1", "doc": uuid.uuid4()}],
        {"id": "S1"},
        [{"id": "S1", "score": float("nan")}],
        [{"id": "S1", "snippet": "x" * 40_000}],
    ],
)
async def test_citations_that_jsonb_cannot_take_are_skipped(app_db, scopes, citations) -> None:
    a, _, _ = scopes
    async with tenant_session(app_db, a.institution_id) as s:
        assert not await store(s, a, "Soru?", unit(0), "Cevap [S1].", citations, NOW, SETTINGS)
        assert await store(s, a, "Soru?", unit(0), "Cevap [S1].", CITES, NOW, SETTINGS)  # the transaction lives on

