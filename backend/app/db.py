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
USER_SETTING = "app.user_id"
SUPPORT_SCOPE_SETTING = "app.support_scope"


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
async def tenant_session(
    db: Database, institution_id: uuid.UUID, *, user_id: uuid.UUID | None = None
) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to one institution (and optionally to the acting user);
    committed on success, rolled back on error."""
    if not isinstance(institution_id, uuid.UUID):
        raise TypeError("institution_id must be a UUID")
    async with db.sessions() as session, session.begin():
        await session.execute(select(func.set_config(TENANT_SETTING, str(institution_id), True)))
        if user_id is not None:
            await _set_user(session, user_id)
        yield session


@asynccontextmanager
async def user_session(db: Database, user_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """A transaction scoped to one user and no institution: the user's own row,
    sessions, recovery codes and membership list; tenant tables read as empty."""
    async with db.sessions() as session, session.begin():
        await _set_user(session, user_id)
        yield session


async def scope_to_institution(session: AsyncSession, institution_id: uuid.UUID) -> None:
    """Narrow an open user-scoped transaction to one institution from here on.

    For platform staff: a row first written under the staff-only policies (no
    tenant set, so tenant policies cannot let it through) and then its audit
    entry, which must be in that institution's chain, in one transaction."""
    if not isinstance(institution_id, uuid.UUID):
        raise TypeError("institution_id must be a UUID")
    await session.execute(select(func.set_config(TENANT_SETTING, str(institution_id), True)))


async def limit_support_scope(session: AsyncSession, scope: str) -> None:
    """Tell the policies which support scope this transaction runs under: with `metadata`,
    document content (versions, chunks) reads as empty whatever the caller queries."""
    if scope not in ("metadata", "content"):
        raise ValueError("unknown support scope")
    await session.execute(select(func.set_config(SUPPORT_SCOPE_SETTING, scope, True)))


async def _set_user(session: AsyncSession, user_id: uuid.UUID) -> None:
    if not isinstance(user_id, uuid.UUID):
        raise TypeError("user_id must be a UUID")
    await session.execute(select(func.set_config(USER_SETTING, str(user_id), True)))


@asynccontextmanager
async def unscoped_session(db: Database) -> AsyncIterator[AsyncSession]:
    """A transaction with no tenant set: for platform-level tables only; tenant tables read as empty."""
    async with db.sessions() as session, session.begin():
        yield session
