"""Alembic environment: async engine, owner role (ARC-021).

The database URL comes from `config.attributes["url"]` (tests) or from
DatabaseAdminSettings (environment / optional `-x env_file=...`).
"""

from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import DatabaseAdminSettings
from app.models import Base

config = context.config
target_metadata = Base.metadata


def _url():
    url = config.attributes.get("url")
    if url is not None:
        return url
    env_file = context.get_x_argument(as_dictionary=True).get("env_file")
    settings = DatabaseAdminSettings(_env_file=env_file) if env_file else DatabaseAdminSettings()
    return settings.require("postgres_owner_password").owner_url()


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async() -> None:
    engine = create_async_engine(_url(), poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise SystemExit("offline SQL generation is not supported; run against a database")
asyncio.run(_run_async())
