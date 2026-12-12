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
