"""Shared fixtures. Tests never import app.main at module level of unit tests (testing rule)."""

from __future__ import annotations

import os
import secrets
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from hypothesis import settings as hypothesis_settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Modules that read settings at import time (the task broker) see a test environment.
os.environ.setdefault("JUSTBOT_ENV", "test")

hypothesis_settings.register_profile("ci", max_examples=200, derandomize=True, deadline=None)
hypothesis_settings.register_profile("deep", max_examples=5000, deadline=None)
hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))



def make_strong_secrets() -> dict[str, str]:
    """Fresh random hex secrets per test; never committed, never placeholder-like."""
    from app.config import SECRET_FIELDS

    return {name: secrets.token_hex(32) for name in SECRET_FIELDS}


@pytest.fixture(autouse=True)
def network_lock(request: pytest.FixtureRequest):
    """No test reaches the network unless marked `live` (ARC-001). Swallowed attempts still fail the test."""
    if request.node.get_closest_marker("live"):
        yield None
        return
    from tests.network_lock import NetworkLock

    lock = NetworkLock(allowed_hosts=_infrastructure_hosts())
    lock.install()
    try:
        yield lock
    finally:
        lock.uninstall()
    if lock.attempts and not request.node.get_closest_marker("network_lock_probe"):
        pytest.fail("test attempted network access: " + "; ".join(lock.attempts[:5]))


def _infrastructure_hosts() -> tuple[str, ...]:
    """Hosts the suite may reach: the configured Postgres and Redis (env or repo .env), nothing else."""
    from app.config import DatabaseAdminSettings

    env_file = REPO_ENV_FILE if REPO_ENV_FILE.exists() else None
    hosts = [DatabaseAdminSettings(_env_file=env_file, justbot_env="test").postgres_host]
    hosts.append(os.environ.get("REDIS_HOST") or _dotenv_value(env_file, "REDIS_HOST") or "")
    return tuple(h for h in hosts if h)


def _dotenv_value(env_file: Path | None, key: str) -> str | None:
    if env_file is None:
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].split("#", 1)[0].strip() or None
    return None


@pytest.fixture
def strong_secrets() -> dict[str, str]:
    return make_strong_secrets()


@pytest.fixture
def settings(strong_secrets: dict[str, str]):
    from app.config import Environment, Settings

    return Settings(justbot_env=Environment.TEST, **strong_secrets)


@pytest.fixture
async def app(settings):
    from app.main import create_app

    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


# ---------------------------------------------------------------------------
# Database fixtures (@pytest.mark.db). One throwaway database per test session,
# bootstrapped with the real roles and migrated with Alembic as the owner role.
# Credentials come from the environment, falling back to the repo `.env` (local dev).
# ---------------------------------------------------------------------------

REPO_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def _db_admin_settings():
    from app.config import DatabaseAdminSettings

    env_file = REPO_ENV_FILE if REPO_ENV_FILE.exists() else None
    settings = DatabaseAdminSettings(_env_file=env_file, justbot_env="test")
    try:
        settings.require(
            "postgres_superuser_password", "postgres_owner_password", "postgres_app_password", "postgres_maint_password"
        )
    except ValueError as exc:
        _no_database(f"database credentials missing ({exc})")
    return settings


def _no_database(reason: str) -> None:
    """CI must run the db tests; a developer without a local Postgres gets an explicit skip."""
    message = f"{reason}; start the compose stack (README: 'Yerel yigin (Docker Compose)')"
    if os.environ.get("CI", "").lower() == "true":
        pytest.fail(message)
    pytest.skip(message)


def _run(coro):
    import asyncio

    return asyncio.run(coro)


@pytest.fixture(scope="session")
def pg():
    """Yields a namespace with URLs for the throwaway test database; dropped afterwards."""
    import types

    import asyncpg
    from alembic import command
    from alembic.config import Config

    from app.config import postgres_url
    from app.db_roles import APP_ROLE, MAINT_ROLE, OWNER_ROLE, RolePasswords, ensure_database, ensure_roles, ensure_schema_privileges

    admin = _db_admin_settings()
    name = f"justbot_test_{secrets.token_hex(4)}"
    su = {
        "host": admin.postgres_host,
        "port": admin.postgres_port,
        "user": admin.postgres_superuser,
        "password": admin.postgres_superuser_password.get_secret_value(),
    }
    passwords = RolePasswords(
        owner=admin.postgres_owner_password.get_secret_value(),
        app=admin.postgres_app_password.get_secret_value(),
        maint=admin.postgres_maint_password.get_secret_value(),
    )

    async def setup() -> None:
        conn = await asyncpg.connect(database="postgres", **su)
        try:
            await ensure_roles(conn, passwords)
            await ensure_database(conn, name)
        finally:
            await conn.close()
        conn = await asyncpg.connect(database=name, **su)
        try:
            await ensure_schema_privileges(conn)
        finally:
            await conn.close()

    async def teardown() -> None:
        conn = await asyncpg.connect(database="postgres", **su)
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await conn.close()

    def url(user: str, password: str, database: str = name):
        return postgres_url(user, password, admin.postgres_host, admin.postgres_port, database)

    def alembic_config(database: str = name) -> Config:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        cfg.attributes["url"] = url(OWNER_ROLE, passwords.owner, database)
        return cfg

    try:
        _run(setup())
    except (OSError, asyncpg.PostgresError) as exc:
        _no_database(f"cannot reach Postgres at {admin.postgres_host}:{admin.postgres_port} ({type(exc).__name__})")
    command.upgrade(alembic_config(), "head")
    try:
        yield types.SimpleNamespace(
            name=name,
            superuser=su,
            app_url=url(APP_ROLE, passwords.app),
            maint_url=url(MAINT_ROLE, passwords.maint),
            owner_url=url(OWNER_ROLE, passwords.owner),
            url=url,
            alembic_config=alembic_config,
            passwords=passwords,
            create_database=lambda db: _run(_create_empty_database(su, passwords, db)),
            drop_database=lambda db: _run(_drop_database(su, db)),
        )
    finally:
        _run(teardown())


async def _create_empty_database(su, passwords, database: str) -> None:
    import asyncpg

    from app.db_roles import ensure_database, ensure_schema_privileges

    conn = await asyncpg.connect(database="postgres", **su)
    try:
        await ensure_database(conn, database)
    finally:
        await conn.close()
    conn = await asyncpg.connect(database=database, **su)
    try:
        await ensure_schema_privileges(conn)
    finally:
        await conn.close()


async def _drop_database(su, database: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(database="postgres", **su)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
    finally:
        await conn.close()


@pytest.fixture
async def app_db(pg):
    from app.db import create_database

    db = create_database(pg.app_url, pool_size=2, max_overflow=0)
    yield db
    await db.dispose()


@pytest.fixture
async def maint_db(pg):
    from app.db import create_database

    db = create_database(pg.maint_url, pool_size=2, max_overflow=0, application_name="justbot-maint")
    yield db
    await db.dispose()


@pytest.fixture
async def superuser_conn(pg):
    import asyncpg

    conn = await asyncpg.connect(database=pg.name, **pg.superuser)
    yield conn
    await conn.close()


# ---------------------------------------------------------------------------
# Redis fixture (@pytest.mark.redis): the configured Redis (compose dev layer or CI container).
# ---------------------------------------------------------------------------


@pytest.fixture
def redis_settings(strong_secrets):
    from app.config import Environment, Settings

    env_file = REPO_ENV_FILE if REPO_ENV_FILE.exists() else None
    values = dict(strong_secrets)
    values["redis_password"] = os.environ.get("REDIS_PASSWORD") or _dotenv_value(env_file, "REDIS_PASSWORD") or ""
    return Settings(
        justbot_env=Environment.TEST,
        redis_host=os.environ.get("REDIS_HOST") or _dotenv_value(env_file, "REDIS_HOST") or "127.0.0.1",
        redis_port=int(os.environ.get("REDIS_PORT") or _dotenv_value(env_file, "REDIS_PORT") or 6379),
        # A separate logical DB so tests never touch the dev stack's queue and limits (DB 0).
        redis_db=int(os.environ.get("REDIS_TEST_DB") or 15),
        **values,
    )


@pytest.fixture
async def redis_client(redis_settings):
    from redis.exceptions import RedisError

    from app.redis_client import create_redis

    client = create_redis(redis_settings)
    try:
        await client.ping()
    except (RedisError, OSError) as exc:
        await client.aclose()
        _no_database(f"cannot reach Redis at {redis_settings.redis_host}:{redis_settings.redis_port} ({type(exc).__name__})")
    yield client
    await client.aclose()
