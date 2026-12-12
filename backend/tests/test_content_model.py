# covers: ING-001, ING-036, ING-037, ING-041, ARC-011, ARC-020, ARC-022, ARC-024, SEC-002
"""Content tables (migration 008): tenant fences, cross-tenant links, invariants, generated search columns."""

from __future__ import annotations

import uuid

import asyncpg
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db import tenant_session
from app.ids import PLATFORM_INSTITUTION_ID, public_id, uuid7
from app.models import Bot, Chunk, Job, Source
from tests.content_seed import public, seed_content, sha

pytestmark = pytest.mark.db


async def institution(conn: asyncpg.Connection, label: str) -> uuid.UUID:
    iid = uuid7()
    await conn.execute(
        "INSERT INTO institutions (id, public_id, name, slug) VALUES ($1, $2, $3, $4)",
        iid, public_id("inst"), f"{label} university", f"{label}-{iid.hex[-12:]}",
    )
    return iid


@pytest.fixture
async def two(superuser_conn):
    a = await institution(superuser_conn, "a")
    b = await institution(superuser_conn, "b")
    return (a, await seed_content(superuser_conn, a, f"A{a.hex[-8:]}"), b, await seed_content(superuser_conn, b, f"B{b.hex[-8:]}"))


# --- tenant fences -----------------------------------------------------------------------------------------------


async def test_a_tenant_reads_and_changes_only_its_own_content(app_db, two) -> None:
    a, ca, _b, cb = two
    async with tenant_session(app_db, a) as s:
        assert (await s.scalars(select(Bot.id))).all() == [ca.bot]
        assert (await s.scalars(select(Chunk.id))).all() == [ca.chunk]
        assert await s.get(Job, cb.job) is None
        assert (await s.execute(update(Chunk).where(Chunk.id == cb.chunk).values(is_active=False))).rowcount == 0
        assert (await s.execute(text("DELETE FROM sources WHERE id = :id"), {"id": cb.source})).rowcount == 0


@pytest.mark.parametrize(
    ("label", "statement"),
    [
        ("source on a foreign bot",
         "INSERT INTO sources (id, public_id, institution_id, bot_id, kind, tier, title) VALUES (:id, :pid, :a, :b_bot, 'note', 1, 't')"),
        ("document on a foreign source",
         "INSERT INTO documents (id, public_id, institution_id, source_id, bot_id, title, content_type)"
         " VALUES (:id, :pid, :a, :b_source, :a_bot, 't', 'pdf')"),
        ("chunk on a foreign version",
         "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, text, text_folded, token_count, content_sha, tier)"
         " VALUES (:id, :a, :a_bot, :b_version, 99, 't', 't', 1, :sha, 2)"),
        ("job on a foreign bot",
         "INSERT INTO jobs (id, public_id, institution_id, bot_id, kind) VALUES (:id, :pid, :a, :b_bot, 'ingest')"),
    ],
)
async def test_a_row_cannot_point_at_another_tenants_parent(app_db, two, label, statement) -> None:
    # Foreign key checks bypass RLS; the composite (id, institution_id) keys are what stop this.
    a, ca, _b, cb = two
    params = {"id": uuid7(), "pid": public("x"), "a": a, "a_bot": ca.bot, "b_bot": cb.bot,
              "b_source": cb.source, "b_version": cb.version, "sha": sha(label)}
    with pytest.raises(IntegrityError, match="foreign key"):
        async with tenant_session(app_db, a) as s:
            await s.execute(text(statement), params)


@pytest.mark.parametrize(
    ("label", "statement"),
    [
        ("chunk of another bot's version",
         "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, text, text_folded, token_count, content_sha, tier)"
         " VALUES (:id, :a, :bot, :other_version, 99, 't', 't', 1, :sha, 2)"),
        ("job of another bot's version",
         "INSERT INTO jobs (id, public_id, institution_id, bot_id, document_version_id, kind) VALUES (:id, :pid, :a, :bot, :other_version, 'ingest')"),
        ("document under another bot's source",
         "INSERT INTO documents (id, public_id, institution_id, source_id, bot_id, title, content_type)"
         " VALUES (:id, :pid, :a, :other_source, :bot, 't', 'pdf')"),
        ("current version of another document",
         "UPDATE documents SET current_version_id = :other_version WHERE id = :document"),
    ],
)
async def test_content_stays_with_its_own_bot_and_document(app_db, superuser_conn, two, label, statement) -> None:
    # Same institution, so tenant keys alone would let these through.
    a, ca, *_ = two
    other = await seed_content(superuser_conn, a, f"O{uuid7().hex[-8:]}")
    params = {"id": uuid7(), "pid": public("x"), "a": a, "bot": ca.bot, "document": ca.document,
              "other_version": other.version, "other_source": other.source, "sha": sha(label)}
    with pytest.raises(IntegrityError, match="foreign key"):
        async with tenant_session(app_db, a) as s:
            await s.execute(text(statement), params)


async def test_platform_collections_are_deduplicated_by_external_id(superuser_conn, two) -> None:
    a, ca, *_ = two
    insert = "INSERT INTO sources (id, public_id, institution_id, bot_id, kind, tier, title, external_id) VALUES ($1, $2, $3, $4, 'push', $5, 't', $6)"
    await superuser_conn.execute(insert, uuid7(), public("src"), PLATFORM_INSTITUTION_ID, None, 4, "kvkk-1")
    with pytest.raises(asyncpg.UniqueViolationError):
        await superuser_conn.execute(insert, uuid7(), public("src"), PLATFORM_INSTITUTION_ID, None, 4, "kvkk-1")
    other = await seed_content(superuser_conn, a, f"E{uuid7().hex[-8:]}")
    # The same external id is fine under another bot, never twice under one.
    await superuser_conn.execute(insert, uuid7(), public("src"), a, other.bot, 3, "news-1")
    await superuser_conn.execute(insert, uuid7(), public("src"), a, ca.bot, 3, "news-1")
    with pytest.raises(asyncpg.UniqueViolationError):
        await superuser_conn.execute(insert, uuid7(), public("src"), a, ca.bot, 3, "news-1")


async def test_current_version_cannot_point_at_another_tenants_version(app_db, two) -> None:
    a, ca, _b, cb = two
    with pytest.raises(IntegrityError, match="foreign key"):
        async with tenant_session(app_db, a) as s:
            await s.execute(text("UPDATE documents SET current_version_id = :v WHERE id = :d"), {"v": cb.version, "d": ca.document})


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE bots SET institution_id = :b WHERE id = :a_bot",
        "UPDATE bots SET public_id = 'bot_x' WHERE id = :a_bot",
        "UPDATE sources SET bot_id = NULL WHERE institution_id = :a",
        "UPDATE sources SET kind = 'push' WHERE institution_id = :a",
        "UPDATE chunks SET text = 'rewritten' WHERE id = :a_chunk",
        "UPDATE chunks SET document_version_id = document_version_id WHERE id = :a_chunk",
        "UPDATE document_versions SET sha256 = sha256 WHERE institution_id = :a",
        "UPDATE jobs SET kind = 'delete' WHERE institution_id = :a",
    ],
)
async def test_identity_and_tenant_columns_are_not_updatable_by_the_app(app_db, two, statement) -> None:
    a, ca, b, _cb = two
    with pytest.raises(DBAPIError, match="permission denied"):
        async with tenant_session(app_db, a) as s:
            await s.execute(text(statement), {"a": a, "b": b, "a_bot": ca.bot, "a_chunk": ca.chunk})


# --- platform collections ----------------------------------------------------------------------------------------


async def test_only_the_platform_tenant_may_hold_content_without_a_bot(app_db, superuser_conn, two) -> None:
    a, *_ = two
    with pytest.raises(IntegrityError, match="platform_collection"):
        async with tenant_session(app_db, a) as s:
            s.add(Source(id=uuid7(), public_id=public("src"), institution_id=a, bot_id=None, kind="note", tier=1, title="t"))
    await superuser_conn.execute(
        "INSERT INTO sources (id, public_id, institution_id, kind, tier, title) VALUES ($1, $2, $3, 'push', 4, 'KVKK')",
        uuid7(), public("src"), PLATFORM_INSTITUTION_ID,
    )


# --- invariants --------------------------------------------------------------------------------------------------


async def test_a_flagged_chunk_cannot_be_active_until_approved(app_db, two) -> None:
    a, ca, *_ = two
    with pytest.raises(IntegrityError, match="review_before_active"):
        async with tenant_session(app_db, a) as s:
            await s.execute(update(Chunk).where(Chunk.id == ca.chunk).values(review_status="pending", flags=["instruction"]))
    async with tenant_session(app_db, a) as s:
        await s.execute(update(Chunk).where(Chunk.id == ca.chunk).values(is_active=False, review_status="pending", flags=["instruction"]))
    async with tenant_session(app_db, a) as s:
        await s.execute(update(Chunk).where(Chunk.id == ca.chunk).values(review_status="approved", is_active=True))


@pytest.mark.parametrize(
    ("state", "code", "ok"),
    [
        ("failed", None, False),
        ("failed", "injection_flagged", False),
        ("failed", "parse_timeout", True),
        ("done", "internal", False),
        ("done", "injection_flagged", True),
        ("done", None, True),
        ("parsing", None, True),
        ("done", "made_up", False),
    ],
)
async def test_a_job_fails_exactly_when_it_carries_a_hard_error_code(app_db, two, state, code, ok) -> None:
    a, ca, *_ = two

    # Written as a new row: the state machine trigger (migration 009) refuses changing the
    # seeded job's state, and here only the CHECK is under test.
    async def write() -> None:
        job = uuid.uuid4()
        async with tenant_session(app_db, a) as s:
            s.add(
                Job(
                    id=job, public_id="job_" + job.hex[:22], institution_id=a, bot_id=ca.bot,
                    document_version_id=ca.version, kind="ingest", state=state, error_code=code,
                )
            )

    if ok:
        await write()
    else:
        with pytest.raises(IntegrityError, match="ck_jobs"):
            await write()


async def test_embedding_and_its_model_come_together(app_db, two) -> None:
    a, ca, *_ = two
    with pytest.raises(IntegrityError, match="embedding_model"):
        async with tenant_session(app_db, a) as s:
            await s.execute(update(Chunk).where(Chunk.id == ca.chunk).values(embedding=[0.0] * 768))
    async with tenant_session(app_db, a) as s:
        await s.execute(update(Chunk).where(Chunk.id == ca.chunk).values(embedding=[1.0] + [0.0] * 767, embedding_model="fake-768"))
        stored = await s.scalar(select(Chunk.embedding).where(Chunk.id == ca.chunk))
    assert len(stored) == 768 and float(stored[0]) == 1.0


async def test_deleting_a_bot_takes_its_content_along(app_db, superuser_conn, two) -> None:
    a, ca, b, cb = two
    async with tenant_session(app_db, a) as s:
        await s.execute(text("DELETE FROM bots WHERE id = :id"), {"id": ca.bot})
    for table in ("sources", "documents", "document_versions", "chunks", "jobs"):
        assert await superuser_conn.fetchval(f"SELECT count(*) FROM {table} WHERE institution_id = $1", a) == 0, table  # noqa: S608
        assert await superuser_conn.fetchval(f"SELECT count(*) FROM {table} WHERE institution_id = $1", b) == 1, table  # noqa: S608


# --- generated search columns (ING-036, ING-037) -------------------------------------------------------------------


async def test_search_columns_are_generated_from_header_text_and_folded_text(app_db, superuser_conn, two) -> None:
    a, ca, *_ = two
    chunk = uuid7()
    async with tenant_session(app_db, a) as s:
        s.add(Chunk(
            id=chunk, institution_id=a, bot_id=ca.bot, document_version_id=ca.version, ordinal=1,
            context_header="Yönetmelik › Sınavlar", text="Bütünleme sınavları dönem sonunda yapılır.",
            text_folded="butunleme sinavlari donem sonunda yapilir.", token_count=7, content_sha=sha("b"), tier=2,
        ))
    async with tenant_session(app_db, a) as s:
        def hit(column: str, config: str, query: str):
            return s.scalar(text(f"SELECT count(*) FROM chunks WHERE id = :id AND {column} @@ plainto_tsquery('{config}', :q)"),  # noqa: S608
                            {"id": chunk, "q": query})

        assert await hit("tsv", "turkish", "sınavı") == 1  # stemmed
        assert await hit("tsv", "turkish", "Yönetmelik") == 1  # the context header is searchable
        assert await hit("tsv_folded", "simple", "butunleme") == 1
        assert await hit("tsv_folded", "simple", "Bütünleme") == 0  # the folded index holds folded text only
    with pytest.raises(asyncpg.GeneratedAlwaysError):
        await superuser_conn.execute("UPDATE chunks SET tsv = to_tsvector('x') WHERE id = $1", chunk)


async def test_content_indexes_exist(superuser_conn) -> None:
    rows = {r["indexname"]: r["indexdef"] for r in await superuser_conn.fetch("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'chunks'")}
    assert "USING hnsw (embedding vector_cosine_ops) WITH (m='16', ef_construction='64')" in rows["ix_chunks_embedding"]
    assert "USING gin (tsv)" in rows["ix_chunks_tsv"]
    assert "USING gin (tsv_folded)" in rows["ix_chunks_tsv_folded"]
    assert "WHERE is_active" in rows["ix_chunks_bot_id_active"]


async def test_bot_slugs_are_unique_within_an_institution_only(app_db, two) -> None:
    a, _ca, b, _cb = two
    async with tenant_session(app_db, a) as s:
        s.add(Bot(id=uuid7(), public_id=public("bot"), institution_id=a, name="x", slug="ogrenci-isleri"))
    async with tenant_session(app_db, b) as s:
        s.add(Bot(id=uuid7(), public_id=public("bot"), institution_id=b, name="x", slug="ogrenci-isleri"))
    with pytest.raises(IntegrityError, match="uq_bots_institution_id_slug"):
        async with tenant_session(app_db, a) as s:
            s.add(Bot(id=uuid7(), public_id=public("bot"), institution_id=a, name="y", slug="ogrenci-isleri"))
