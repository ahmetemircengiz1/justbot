"""Operator entry points (not app code; owns the event loop).

    python manage.py db-bootstrap [--env-file ../.env]
    python manage.py platform-domains example.org [more.example ...]
    python manage.py invite --institution platform --email you@example.org --role owner
    python manage.py grant-staff --email you@example.org --role admin
    python manage.py revoke-staff --email you@example.org
    python manage.py audit-verify --anchors /anchors/audit-anchors.jsonl [--institution slug] [--init]
    python manage.py collection-import --key kvkk --name "KVKK" --url https://... [--effective 2026-01-01] FILE
    python manage.py loadtest-seed [--embed-origin https://loadtest.localhost]   (local/test, FAKE_PROFILE=load)

`collection-import` adds a document (or its new version) to a shared legislation collection of
the platform tenant (ING-110, ING-112). It runs as the maintenance role, stores the file under
OBJECT_STORE_ROOT and queues the ingest job; the worker indexes it and raises the content
version of every bot that reads the collection.

`db-bootstrap` needs superuser credentials once per cluster: it creates or
re-asserts the three roles, the database, extensions and schema privileges.
Run `alembic upgrade head` afterwards (as the owner role).

The staff commands bootstrap the platform gate (decision record
2026-12-07-platform-kapisi-ve-davetler) and run as the maintenance role.
`invite` prints the acceptance link to this terminal only: it is never
logged, and it is the only copy.

`audit-verify` checks every institution's audit hash chain against the last
head anchors in `--anchors` (a file kept outside the database), appends the
new heads to it and prints one JSON line per institution. Exit code 0 only
when every chain is intact; 1 when any is broken or cut short; 2 on usage
errors (unknown institution; a missing, unreadable, damaged or unwritable
anchor file). `--init` is for the very first run only: without it a missing
anchor file is an error, so a mistyped path never turns truncation
detection off.
"""

from __future__ import annotations

import argparse
import asyncio
import json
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


async def _operator(settings: DatabaseAdminSettings, args: argparse.Namespace) -> int:
    from app.clock import system_clock
    from app.db import create_database
    from app.services.identity import operator
    from app.services.identity.invites import invite_link

    db = create_database(settings.maint_url(), pool_size=1, max_overflow=0, statement_timeout_ms=15_000)
    now = system_clock()
    try:
        if args.command == "platform-domains":
            domains = await operator.set_platform_domains(db, args.domains, now)
            logger.info("platform_domains_set count=%d", len(domains))
        elif args.command == "invite":
            origin = settings.panel_origin_for_links()  # before anything is stored
            stored = await operator.invite_by_slug(db, args.institution, args.email, args.role, now)
            logger.info("invite_created invite=%s", stored.public_id)
            # stdout, not the log: the operator copies it once.
            print(invite_link(origin, stored.token))  # noqa: T201 - operator terminal
        elif args.command == "grant-staff":
            await operator.grant_staff(db, args.email, args.role, now)
            logger.info("staff_granted role=%s", args.role)
        elif args.command == "audit-verify":
            return await _audit_verify(db, args, now)
        elif args.command == "collection-import":
            return await _collection_import(db, args, now)
        elif args.command == "loadtest-seed":
            return await _loadtest_seed(db, args)
        elif args.command == "revoke-staff":
            removed = await operator.revoke_staff(db, args.email)
            logger.info("staff_revoked removed=%s", removed)
    except operator.OperatorError as exc:
        print(f"error: {exc}", file=sys.stderr)  # noqa: T201 - operator terminal
        return 2
    finally:
        await db.dispose()
    return 0


async def _audit_verify(db, args: argparse.Namespace, now) -> int:
    from pathlib import Path

    from app.services.audit.verify import AnchorFileError, anchor_line, append_anchors, check_writable, read_anchors, verify_all

    path = Path(args.anchors)
    try:
        check_writable(path)
        anchors = read_anchors(path, init=args.init)
    except AnchorFileError as exc:
        print(f"error: {exc}", file=sys.stderr)  # noqa: T201 - operator terminal
        return 2
    results = await verify_all(db, anchors, slug=args.institution)
    if args.institution is not None and not results:
        print("error: no such institution", file=sys.stderr)  # noqa: T201 - operator terminal
        return 2
    new_lines = []
    for result in results:
        print(  # noqa: T201 - operator terminal (the report itself)
            json.dumps(
                {
                    "institution": result.slug,
                    "rows": result.rows,
                    "broken": list(result.broken),
                    "truncated": result.truncated,
                    "ok": result.ok,
                }
            )
        )
        line = anchor_line(result, now) if result.ok else None
        if line is not None:
            new_lines.append(line)
    failed = [r.slug for r in results if not r.ok]
    try:
        # Only intact heads become anchors: a damaged chain must not overwrite the last good one.
        append_anchors(path, new_lines)
    except AnchorFileError as exc:
        print(f"error: {exc}", file=sys.stderr)  # noqa: T201 - operator terminal
        return 1 if failed else 2
    logger.info("audit_verify_done institutions=%d failed=%d", len(results), len(failed))
    return 1 if failed else 0


async def _collection_import(db, args: argparse.Namespace, now) -> int:
    from datetime import date
    from pathlib import Path

    from pydantic import ValidationError

    from app.config import Settings
    from app.providers import build_object_store
    from app.providers.local_object_store import LocalObjectStore
    from app.services.content.collections import CollectionImportError, import_document

    try:
        settings = Settings(_env_file=args.env_file) if args.env_file else Settings()
        store = build_object_store(settings) if settings.object_store_root else None
    except (ValidationError, RuntimeError):
        print("error: settings or OBJECT_STORE_ROOT unusable", file=sys.stderr)  # noqa: T201 - operator terminal
        return 2
    # Only the worker's own volume: an in-memory store would lose the file when this ends.
    if not isinstance(store, LocalObjectStore):
        print("error: OBJECT_STORE_ROOT is not set", file=sys.stderr)  # noqa: T201 - operator terminal
        return 2
    path = Path(args.file)
    try:
        effective = date.fromisoformat(args.effective) if args.effective else None
        data = path.read_bytes()
    except (OSError, ValueError):
        print("error: unreadable file or effective date", file=sys.stderr)  # noqa: T201 - operator terminal
        return 2
    try:
        done = await import_document(
            db,
            store,
            key=args.key,
            name=args.name,
            official_url=args.url,
            effective_date=effective,
            filename=path.name,
            data=data,
            now=now,
        )
    except CollectionImportError as exc:
        print(f"error: {exc}", file=sys.stderr)  # noqa: T201 - operator terminal
        return 2
    logger.info(
        "collection_imported collection=%s document=%s version=%d queued=%s",
        done.collection_public_id,
        done.document_public_id,
        done.version_no,
        done.job_public_id is not None,
    )
    return 0


async def _loadtest_seed(db, args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from pydantic import ValidationError

    from app.config import Settings
    from app.services.ops.loadtest_seed import check_allowed, seed

    try:
        settings = Settings(_env_file=args.env_file) if args.env_file else Settings()
        check_allowed(settings)
    except (ValidationError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)  # noqa: T201 - operator terminal
        return 2
    seeded = await seed(db, settings, args.embed_origin)
    logger.info("loadtest_seeded institution=%s bot=%s", seeded.institution, seeded.bot)
    # stdout, not the log: the load client reads the key from here (a local test key).
    print(json.dumps(asdict(seeded)))  # noqa: T201 - operator terminal
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="manage.py")
    sub = parser.add_subparsers(dest="command", required=True)
    boot = sub.add_parser("db-bootstrap", help="create/re-assert roles, database, extensions")
    boot.add_argument("--env-file", default=None, help="read settings from this dotenv file (local only)")
    domains = sub.add_parser("platform-domains", help="set the platform tenant's allowed e-mail domains")
    domains.add_argument("domains", nargs="+")
    invite = sub.add_parser("invite", help="create an invite and print its link (operator only)")
    invite.add_argument("--institution", required=True, help="institution slug, e.g. platform")
    invite.add_argument("--email", required=True)
    invite.add_argument("--role", required=True, choices=["owner", "editor", "viewer"])
    grant = sub.add_parser("grant-staff", help="give an existing account a platform staff role")
    grant.add_argument("--email", required=True)
    grant.add_argument("--role", required=True, choices=["support", "admin"])
    revoke = sub.add_parser("revoke-staff", help="remove an account's platform staff role")
    revoke.add_argument("--email", required=True)
    verify = sub.add_parser("audit-verify", help="verify audit hash chains and append head anchors")
    verify.add_argument("--anchors", required=True, help="anchor file (JSON lines), kept outside the database")
    verify.add_argument("--institution", default=None, help="only this institution slug")
    verify.add_argument("--init", action="store_true", help="first run only: start a new anchor file")
    collection = sub.add_parser("collection-import", help="add a document to a shared legislation collection")
    collection.add_argument("--key", required=True, help="the collection's key, e.g. kvkk")
    collection.add_argument("--name", required=True)
    collection.add_argument("--url", required=True, help="the official source (https)")
    collection.add_argument("--effective", default=None, help="effective date, YYYY-MM-DD")
    collection.add_argument("file")
    load = sub.add_parser("loadtest-seed", help="local/test only: the load test's institution, bot and widget")
    load.add_argument("--embed-origin", default="https://loadtest.localhost", help="the page the widget is embedded in")
    for command in (domains, invite, grant, revoke, verify, collection, load):
        command.add_argument("--env-file", default=None, help="read settings from this dotenv file (local only)")
    args = parser.parse_args(argv)
    configure_logging()
    if args.command == "db-bootstrap":
        settings = DatabaseAdminSettings(_env_file=args.env_file) if args.env_file else DatabaseAdminSettings()
        settings.require(
            "postgres_superuser_password", "postgres_owner_password", "postgres_app_password", "postgres_maint_password"
        )
        asyncio.run(db_bootstrap(settings))
        return 0
    settings = DatabaseAdminSettings(_env_file=args.env_file) if args.env_file else DatabaseAdminSettings()
    settings.require("postgres_maint_password")
    return asyncio.run(_operator(settings, args))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
