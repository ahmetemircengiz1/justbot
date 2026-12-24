# covers: CON-023, ARC-020
"""Migrations: up/down/up on a fresh and on an existing database; models match the schema."""

from __future__ import annotations

import secrets

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.ext.asyncio import create_async_engine

from app.ids import PLATFORM_INSTITUTION_ID
from app.models import Base

pytestmark = pytest.mark.db


def test_fresh_database_up_down_up(pg) -> None:
    name = f"justbot_mig_{secrets.token_hex(4)}"
    pg.create_database(name)
    try:
        cfg = pg.alembic_config(name)
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
    finally:
        pg.drop_database(name)


def test_existing_database_down_one_and_up(pg) -> None:
    cfg = pg.alembic_config()
    command.downgrade(cfg, "-1")
    command.upgrade(cfg, "head")


async def test_models_match_migrated_schema(pg) -> None:
    engine = create_async_engine(pg.owner_url)
    try:
        async with engine.connect() as conn:
            diff = await conn.run_sync(lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata))
    finally:
        await engine.dispose()
    assert diff == []


def test_platform_id_matches_seed_migration() -> None:
    from pathlib import Path

    seed = (Path(__file__).resolve().parents[1] / "alembic/versions/002_seed_platform_institution.py").read_text(encoding="utf-8")
    assert str(PLATFORM_INSTITUTION_ID) in seed


def test_downgrading_010_turns_corrupt_document_jobs_into_internal(pg) -> None:
    # covers: ING-020 (migration 010 is reversible with existing rows)
    import asyncio
    import uuid

    import asyncpg

    from tests.content_seed import public, seed_content

    name = f"justbot_mig_{secrets.token_hex(4)}"
    job = uuid.uuid4()

    async def sql(work):
        conn = await asyncpg.connect(database=name, **pg.superuser)
        try:
            return await work(conn)
        finally:
            await conn.close()

    async def seed(conn):
        seeded = await seed_content(conn, PLATFORM_INSTITUTION_ID, "Mig")
        await conn.execute(
            "INSERT INTO jobs (id, public_id, institution_id, bot_id, document_version_id, kind, state, error_code, finished_at)"
            " VALUES ($1, $2, $3, $4, $5, 'ingest', 'failed', 'corrupt_document', now())",
            job, public("job"), PLATFORM_INSTITUTION_ID, seeded.bot, seeded.version,
        )

    async def set_corrupt(conn):
        await conn.execute("UPDATE jobs SET error_code = 'corrupt_document' WHERE id = $1", job)

    pg.create_database(name)
    try:
        cfg = pg.alembic_config(name)
        command.upgrade(cfg, "head")
        asyncio.run(sql(seed))
        command.downgrade(cfg, "009")
        assert asyncio.run(sql(lambda conn: conn.fetchval("SELECT error_code FROM jobs WHERE id = $1", job))) == "internal"
        with pytest.raises(asyncpg.CheckViolationError):
            asyncio.run(sql(set_corrupt))
        command.upgrade(cfg, "head")
        asyncio.run(sql(set_corrupt))
    finally:
        pg.drop_database(name)


def test_downgrading_023_with_gate_rows_keeps_the_publish_history(pg) -> None:
    # covers: CON-023 (migration 023 is reversible with gate runs and gated publishes present)
    import asyncio

    import asyncpg

    from tests.content_seed import seed_content
    from tests.gate_seed import seed_gate_run

    name = f"justbot_mig_{secrets.token_hex(4)}"

    async def sql(work):
        conn = await asyncpg.connect(database=name, **pg.superuser)
        try:
            return await work(conn)
        finally:
            await conn.close()

    async def seed(conn):
        seeded = await seed_content(conn, PLATFORM_INSTITUTION_ID, "Mig")
        bot = await conn.fetchval("SELECT public_id FROM bots WHERE id = $1", seeded.bot)
        run = await seed_gate_run(conn, bot, None, outcome=None, job_state="evaluating")
        await conn.execute("UPDATE gate_runs SET outcome = 'passed', finished_at = now() WHERE public_id = $1", run)
        await conn.execute(
            "INSERT INTO bot_status_changes (id, institution_id, bot_id, status, reason, content_version, actor_id,"
            " created_at, gate_run_id) SELECT gen_random_uuid(), institution_id, bot_id, 'published', NULL, 1, 'usr_x',"
            " now(), id FROM gate_runs WHERE public_id = $1",
            run,
        )
        # A job removed does not take the run, nor the publish record with it.
        job = await conn.fetchval("SELECT job_id FROM gate_runs WHERE public_id = $1", run)
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute("DELETE FROM jobs WHERE id = $1", job)

    async def after(conn):
        return (
            await conn.fetchval("SELECT count(*) FROM jobs WHERE kind = 'gate'"),
            await conn.fetchval("SELECT reason FROM bot_status_changes WHERE institution_id = $1", PLATFORM_INSTITUTION_ID),
        )

    pg.create_database(name)
    try:
        cfg = pg.alembic_config(name)
        command.upgrade(cfg, "head")
        asyncio.run(sql(seed))
        command.downgrade(cfg, "022")
        assert asyncio.run(sql(after)) == (0, "Yayın kapısından geçti.")
        command.upgrade(cfg, "head")
    finally:
        pg.drop_database(name)


def test_downgrading_024_clears_the_profile_vectors(pg) -> None:
    # covers: CON-023, ING-052 (migration 024 is reversible with built profiles present)
    import asyncio

    import asyncpg

    from tests.content_seed import seed_content

    name = f"justbot_mig_{secrets.token_hex(4)}"

    async def sql(work):
        conn = await asyncpg.connect(database=name, **pg.superuser)
        try:
            return await work(conn)
        finally:
            await conn.close()

    async def seed(conn):
        seeded = await seed_content(conn, PLATFORM_INSTITUTION_ID, "Mig")
        vector = "[" + ",".join(["1"] + ["0"] * 767) + "]"
        await conn.execute(
            "UPDATE bots SET profile_embedding = $2::text::vector, profile_model = 'm@768' WHERE id = $1", seeded.bot, vector
        )

    async def vectors(conn):
        return await conn.fetchval("SELECT count(*) FROM bots WHERE profile_embedding IS NOT NULL")

    pg.create_database(name)
    try:
        cfg = pg.alembic_config(name)
        command.upgrade(cfg, "head")
        asyncio.run(sql(seed))
        command.downgrade(cfg, "023")
        assert asyncio.run(sql(vectors)) == 0
        command.upgrade(cfg, "head")
    finally:
        pg.drop_database(name)
