"""Async database access and tenant scoping (ARC-020…023).

The app connects only as `justbot_app`, a role without BYPASSRLS. Every unit of
work that touches tenant data runs inside `tenant_session()`, which opens a
transaction and sets `app.institution_id` with `set_config(..., true)` (the
bound-parameter form of `SET LOCAL`). A session that never set the tenant sees
zero tenant rows, because the policies compare against NULL.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import func, select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

TENANT_SETTING = "app.institution_id"


@dataclass(frozen=True)
class Database:
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]

    async def dispose(self) -> None:
        await self.engine.dispose()

    async def ping(self) -> bool:
        async with self.engine.connect() as conn:
            return (await conn.execute(text("SELECT 1"))).scalar_one() == 1


def create_database(
    url: URL,
    *,
    pool_size: int = 10,
    max_overflow: int = 10,
    statement_timeout_ms: int = 15_000,
    application_name: str = "justbot-api",
) -> Database:
    engine = create_async_engine(
        url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args={
            "server_settings": {
                "application_name": application_name,
                "statement_timeout": str(statement_timeout_ms),
                "idle_in_transaction_session_timeout": "60000",
            }
        },
    )
    return Database(engine=engine, sessions=async_sessionmaker(engine, expire_on_commit=False))


@asynccontextmanager
async def tenant_session(db: Database, institution_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to one institution; committed on success, rolled back on error."""
    if not isinstance(institution_id, uuid.UUID):
        raise TypeError("institution_id must be a UUID")
    async with db.sessions() as session, session.begin():
        await session.execute(select(func.set_config(TENANT_SETTING, str(institution_id), True)))
        yield session


@asynccontextmanager
async def unscoped_session(db: Database) -> AsyncIterator[AsyncSession]:
    """A transaction with no tenant set: for platform-level tables only; tenant tables read as empty."""
    async with db.sessions() as session, session.begin():
        yield session
