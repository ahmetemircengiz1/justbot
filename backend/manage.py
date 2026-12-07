"""Operator entry points (not app code; owns the event loop).

    python manage.py db-bootstrap [--env-file ../.env]

`db-bootstrap` needs superuser credentials once per cluster: it creates or
re-asserts the three roles, the database, extensions and schema privileges.
Run `alembic upgrade head` afterwards (as the owner role).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

import asyncpg

from app.config import DatabaseAdminSettings
from app.db_roles import RolePasswords, ensure_database, ensure_roles, ensure_schema_privileges
from app.logging_setup import configure_logging

logger = logging.getLogger("manage")


async def db_bootstrap(settings: DatabaseAdminSettings) -> None:
    passwords = RolePasswords(
        owner=settings.postgres_owner_password.get_secret_value(),
        app=settings.postgres_app_password.get_secret_value(),
        maint=settings.postgres_maint_password.get_secret_value(),
    )
    common = {
        "host": settings.postgres_host,
        "port": settings.postgres_port,
        "user": settings.postgres_superuser,
        "password": settings.postgres_superuser_password.get_secret_value(),
    }
    conn = await asyncpg.connect(database="postgres", **common)
    try:
        await ensure_roles(conn, passwords)
        await ensure_database(conn, settings.postgres_db)
    finally:
        await conn.close()
    conn = await asyncpg.connect(database=settings.postgres_db, **common)
    try:
        await ensure_schema_privileges(conn)
    finally:
        await conn.close()
    logger.info("db_bootstrap_done database=%s", settings.postgres_db)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="manage.py")
    sub = parser.add_subparsers(dest="command", required=True)
    boot = sub.add_parser("db-bootstrap", help="create/re-assert roles, database, extensions")
    boot.add_argument("--env-file", default=None, help="read settings from this dotenv file (local only)")
    args = parser.parse_args(argv)
    configure_logging()
    if args.command == "db-bootstrap":
        settings = DatabaseAdminSettings(_env_file=args.env_file) if args.env_file else DatabaseAdminSettings()
        settings.require(
            "postgres_superuser_password", "postgres_owner_password", "postgres_app_password", "postgres_maint_password"
        )
        asyncio.run(db_bootstrap(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
