"""Database roles and privileges bootstrap (ARC-021).

Run once per cluster/database by an operator with superuser credentials
(`python manage.py db-bootstrap`). It is idempotent and re-applies the role
attributes every time, so drift (e.g. someone granting BYPASSRLS) is undone.

Roles:
- `justbot_owner`: owns the schema; Alembic migrations run as this role.
- `justbot_app`: what the API and workers use; no BYPASSRLS, no DDL.
- `justbot_maint`: platform maintenance (retention purge, platform corpus);
  crosses tenants only through explicit policies, never BYPASSRLS.

Passwords are sent as SCRAM-SHA-256 verifiers computed here, so the plain
password never appears in server statement logs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass

import asyncpg

OWNER_ROLE = "justbot_owner"
APP_ROLE = "justbot_app"
MAINT_ROLE = "justbot_maint"
ROLES = (OWNER_ROLE, APP_ROLE, MAINT_ROLE)
EXTENSIONS = ("vector", "pg_trgm", "unaccent", "citext")
SCRAM_ITERATIONS = 4096
ROLE_ATTRIBUTES = "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"


@dataclass(frozen=True)
class RolePasswords:
    owner: str
    app: str
    maint: str

    def for_role(self, role: str) -> str:
        return {OWNER_ROLE: self.owner, APP_ROLE: self.app, MAINT_ROLE: self.maint}[role]


def scram_sha256_verifier(password: str, *, salt: bytes | None = None, iterations: int = SCRAM_ITERATIONS) -> str:
    """Postgres-compatible SCRAM verifier. Passwords must be ASCII (generated tokens are), so SASLprep is a no-op."""
    if not password or not password.isascii():
        raise ValueError("database passwords must be non-empty ASCII")
    salt = salt or os.urandom(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    b64 = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


async def _quoted(conn: asyncpg.Connection, template: str, *args: str) -> str:
    """Let the server quote identifiers/literals (format %I / %L) for utility statements that cannot bind."""
    return await conn.fetchval("SELECT format($1::text, VARIADIC $2::text[])", template, list(args))


async def ensure_roles(conn: asyncpg.Connection, passwords: RolePasswords) -> None:
    verifiers = {role: scram_sha256_verifier(passwords.for_role(role)) for role in ROLES}  # validate all first
    for role, verifier in verifiers.items():
        exists = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role)
        verb = "ALTER" if exists else "CREATE"
        await conn.execute(await _quoted(conn, f"{verb} ROLE %I WITH {ROLE_ATTRIBUTES} PASSWORD %L", role, verifier))


async def ensure_database(conn: asyncpg.Connection, database: str) -> None:
    exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", database)
    if not exists:
        await conn.execute(await _quoted(conn, "CREATE DATABASE %I OWNER %I ENCODING 'UTF8' TEMPLATE template0", database, OWNER_ROLE))
    await conn.execute(await _quoted(conn, "ALTER DATABASE %I OWNER TO %I", database, OWNER_ROLE))
    await conn.execute(await _quoted(conn, "REVOKE ALL ON DATABASE %I FROM PUBLIC", database))
    for role in ROLES:
        # CONNECT only: no TEMPORARY, so no role can shadow tables with pg_temp objects.
        await conn.execute(await _quoted(conn, "REVOKE TEMPORARY ON DATABASE %I FROM %I", database, role))
        await conn.execute(await _quoted(conn, "GRANT CONNECT ON DATABASE %I TO %I", database, role))


async def ensure_schema_privileges(conn: asyncpg.Connection) -> None:
    """Run while connected to the target database as superuser."""
    for extension in EXTENSIONS:
        await conn.execute(await _quoted(conn, "CREATE EXTENSION IF NOT EXISTS %I", extension))
    await conn.execute(await _quoted(conn, "ALTER SCHEMA public OWNER TO %I", OWNER_ROLE))
    await conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    for role in (APP_ROLE, MAINT_ROLE):
        await conn.execute(await _quoted(conn, "GRANT USAGE ON SCHEMA public TO %I", role))
