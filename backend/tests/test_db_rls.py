# covers: ARC-020, ARC-021, ARC-022, ARC-024, ARC-030, SEC-002
"""Row-level security and role privileges against a real Postgres."""

from __future__ import annotations

import uuid

import asyncpg
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, ProgrammingError

from app.db import Database, tenant_session, unscoped_session
from app.ids import PLATFORM_INSTITUTION_ID, public_id, uuid7
from app.models import AuditLog, Institution
from app.services.audit.chain import record, verify_chain

pytestmark = pytest.mark.db


async def make_institution(db: Database, slug_hint: str = "uni") -> uuid.UUID:
    iid = uuid7()
    async with tenant_session(db, iid) as s:
        s.add(Institution(id=iid, public_id=public_id("inst"), name=f"{slug_hint} university", slug=f"{slug_hint}-{iid.hex[-12:]}"))
    return iid


async def test_app_role_cannot_bypass_rls(app_db: Database) -> None:
    async with unscoped_session(app_db) as s:
        row = (await s.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"))).one()
    assert row == (False, False)


async def test_session_without_tenant_sees_zero_rows(app_db: Database) -> None:
    await make_institution(app_db)
    async with unscoped_session(app_db) as s:
        assert (await s.execute(select(Institution))).all() == []
        assert (await s.execute(select(AuditLog))).all() == []


async def test_tenant_sees_only_itself(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    async with tenant_session(app_db, a) as s:
        ids = (await s.scalars(select(Institution.id))).all()
        assert ids == [a]
        assert await s.get(Institution, b) is None


async def test_tenant_cannot_write_other_tenant(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    async with tenant_session(app_db, a) as s:
        result = await s.execute(update(Institution).where(Institution.id == b).values(name="hijacked"))
        assert result.rowcount == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(app_db, a) as s:
            s.add(Institution(id=uuid7(), public_id=public_id("inst"), name="x", slug=f"x-{uuid7().hex[-12:]}"))


async def test_row_security_off_is_refused(app_db: Database) -> None:
    await make_institution(app_db)
    with pytest.raises(DBAPIError, match="row-level security"):
        async with unscoped_session(app_db) as s:
            await s.execute(text("SET LOCAL row_security = off"))
            await s.execute(select(Institution))


async def test_app_role_cannot_run_ddl(app_db: Database) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with unscoped_session(app_db) as s:
            await s.execute(text("CREATE TABLE sneaky (id int)"))


async def test_tenant_session_requires_uuid(app_db: Database) -> None:
    with pytest.raises(TypeError):
        async with tenant_session(app_db, "' OR 1=1 --"):  # type: ignore[arg-type]
            pass


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_log SET action = 'tampered'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
    ],
)
async def test_audit_log_is_append_only_for_app(app_db: Database, statement: str) -> None:
    a = await make_institution(app_db)
    async with tenant_session(app_db, a) as s:
        await record(s, institution_id=a, actor_type="system", action="test_event")
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with tenant_session(app_db, a) as s:
            await s.execute(text(statement))


async def test_audit_insert_for_other_tenant_is_refused(app_db: Database) -> None:
    a = await make_institution(app_db, "a")
    b = await make_institution(app_db, "b")
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(app_db, a) as s:
            await record(s, institution_id=b, actor_type="system", action="forged")


async def test_audit_chain_links_and_ignores_supplied_chain_fields(app_db: Database) -> None:
    a = await make_institution(app_db)
    async with tenant_session(app_db, a) as s:
        for n in range(3):
            await record(s, institution_id=a, actor_type="user", actor_id=f"usr_{n}", action="bot_published", metadata={"n": n})
        s.add(AuditLog(id=uuid7(), institution_id=a, actor_type="system", action="forged_chain", chain_index=999, prev_hash=b"x", row_hash=b"y"))
    async with tenant_session(app_db, a) as s:
        rows = (await s.scalars(select(AuditLog).order_by(AuditLog.chain_index))).all()
        report = await verify_chain(s, a)
    assert [r.chain_index for r in rows] == [1, 2, 3, 4]
    assert rows[0].prev_hash == bytes(32)
    assert rows[1].prev_hash == rows[0].row_hash
    assert report.rows == 4 and report.intact


@pytest.mark.parametrize(
    ("tamper", "expected_broken"),
    [
        ("UPDATE audit_log SET action = 'covered_up' WHERE institution_id = $1 AND chain_index = 2", (2,)),
        ("DELETE FROM audit_log WHERE institution_id = $1 AND chain_index = 2", (3,)),
    ],
)
async def test_chain_verifier_finds_tampering(
    app_db: Database, superuser_conn: asyncpg.Connection, tamper: str, expected_broken: tuple[int, ...]
) -> None:
    a = await make_institution(app_db)
    async with tenant_session(app_db, a) as s:
        for n in range(3):
            await record(s, institution_id=a, actor_type="system", action=f"event_{n}")
    await superuser_conn.execute(tamper, a)
    async with tenant_session(app_db, a) as s:
        report = await verify_chain(s, a)
    assert report.broken == expected_broken


async def test_maint_sees_platform_tenant(maint_db: Database) -> None:
    async with unscoped_session(maint_db) as s:
        platform = await s.get(Institution, PLATFORM_INSTITUTION_ID)
    assert platform is not None and platform.slug == "platform"


async def test_maint_cannot_change_audit_log(maint_db: Database) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with unscoped_session(maint_db) as s:
            await s.execute(text("DELETE FROM audit_log"))
