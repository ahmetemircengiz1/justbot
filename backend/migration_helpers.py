"""Helpers shared by Alembic revisions (importable because alembic.ini prepends backend/)."""

from __future__ import annotations

from alembic import op


def execute_script(sql: str) -> None:
    """Run a static multi-statement SQL script in the migration's transaction.

    asyncpg's prepared statements accept one command only; the raw connection's
    simple-query `execute` accepts a whole script. Never pass user input here.
    """
    adapted = op.get_bind().connection.dbapi_connection
    adapted.run_async(lambda raw: raw.execute(sql))
