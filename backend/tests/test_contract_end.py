# covers: SEC-135, SEC-002, OPS-060
"""Contract end (#174): a platform admin ends an institution, its keys stop at once and nothing
answers; only its owners may export, until the daily job deletes every row and file of it but
the audit chain and tells them; another institution is untouched and reruns are safe."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.db import tenant_session, unscoped_session
from app.services.content.jobs import JobRunner, RunPolicy
from app.services.privacy.contract_end import CHECKED_EMPTY, purge_ended, purge_institution, stamp
from tests.content_seed import seed_content
from tests.test_members import join, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)
from tests.test_platform_invites import call, gate_open, make_staff  # noqa: F401  (fixture)
from tests.test_push import api, ready
from tests.test_tenant_isolation import TENANT_TABLES_SQL, make_tenant

pytestmark = [pytest.mark.db, pytest.mark.redis]

KEPT = {"institutions", "audit_log"}  # the row anchors the audit chain; audit records stay by law
NEW_DELETE_TABLES = ("api_keys", "usage_daily", "usage_reports", "support_access_grants")


class Store:
    def __init__(self) -> None:
        self.deleted: list[tuple[str, uuid.UUID]] = []

    async def delete(self, key: str, institution_id: uuid.UUID) -> bool:
        self.deleted.append((key, institution_id))
        return True


async def end(panel_app, http, clock, superuser_conn, pid: str):
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    return await call(http, "POST", f"/institutions/{pid}/end", staff.access), staff


async def rows_of(superuser_conn, iid: uuid.UUID) -> dict[str, int]:
    counts = {}
    for row in await superuser_conn.fetch(TENANT_TABLES_SQL):
        table = row["relname"]
        if table in KEPT:
            continue
        counts[table] = await superuser_conn.fetchval(f"SELECT count(*) FROM {table} WHERE institution_id = $1", iid)
    return counts


async def test_ending_revokes_the_keys_and_nothing_answers(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, bot, key = await ready(panel_app, http, clock, superuser_conn)
    ended, staff = await end(panel_app, http, clock, superuser_conn, pid)
    assert ended.status_code == 200 and ended.json()["status"] == "ended"
    assert await superuser_conn.fetchval("SELECT count(*) FROM api_keys WHERE institution_id = $1 AND revoked_at IS NULL", iid) == 0
    assert (await api(http, "GET", "/jobs/job_" + "a" * 22, key)).status_code == 401
    entry = await superuser_conn.fetchrow(
        "SELECT metadata FROM audit_log WHERE institution_id = $1 AND action = 'institution.ended'", iid
    )
    assert json.loads(entry["metadata"])["keys_revoked"] == 1
    # Final: neither ended again nor brought back.
    assert_problem(await call(http, "POST", f"/institutions/{pid}/end", staff.access), 409)
    assert_problem(await call(http, "POST", f"/institutions/{pid}/activate", staff.access), 409)
    # The panel is closed but for the owners' export.
    assert (await req(http, "GET", f"/{pid}/bots", owner)).status_code == 403


async def test_only_the_owners_export_while_ended(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, bot, _ = await ready(panel_app, http, clock, superuser_conn)
    seeded = await seed_content(superuser_conn, iid, "Bitis")
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    assert (await end(panel_app, http, clock, superuser_conn, pid))[0].status_code == 200
    assert (await req(http, "POST", f"/{pid}/export/conversations", editor)).status_code == 403
    conversations = await req(http, "POST", f"/{pid}/export/conversations", owner)
    assert conversations.status_code == 200, conversations.text
    lines = [json.loads(line) for line in conversations.text.splitlines()]
    assert any(line["text_masked"] == "Bitis canary question" for line in lines)
    documents = await req(http, "POST", f"/{pid}/export/documents", owner)
    listed = [json.loads(line) for line in documents.text.splitlines()]
    assert any(d["document"] == seeded.document_public and d["original"].endswith("/original") for d in listed)
    assert (await req(http, "POST", f"/{pid}/export/everything", owner)).status_code in (404, 405)
    actions = await superuser_conn.fetch(
        "SELECT metadata FROM audit_log WHERE institution_id = $1 AND action = 'institution.exported'", iid
    )
    assert sorted(json.loads(a["metadata"])["part"] for a in actions) == ["conversations", "documents"]


async def test_the_purge_leaves_nothing_but_the_audit_chain(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    # Every tenant table holds rows of both: the isolation scan's canary tenants.
    ending = await make_tenant(panel_app, http, clock, superuser_conn, "End", [staff])
    other = await make_tenant(panel_app, http, clock, superuser_conn, "Kept", [staff])
    iid, pid, owner = ending.iid, ending.ids["institution"], ending.owner
    before = await rows_of(superuser_conn, iid)
    assert all(before[t] for t in NEW_DELETE_TABLES), before  # the new grants delete real rows
    before_other = await rows_of(superuser_conn, other.iid)
    assert (await call(http, "POST", f"/institutions/{pid}/end", staff.access)).status_code == 200
    # Not due yet: the window is still open.
    store, mailer = Store(), panel_app.state.mailer
    await purge_ended(panel_app.state.db, store, mailer)
    assert await rows_of(superuser_conn, iid) == before
    await superuser_conn.execute("UPDATE institutions SET ended_at = ended_at - interval '29 days' WHERE id = $1", iid)
    sent = len(mailer.outbox)
    await purge_ended(panel_app.state.db, store, mailer)
    left = await rows_of(superuser_conn, iid)
    assert {table: n for table, n in left.items() if n} == {}, "rows of the ended institution remain"
    assert await rows_of(superuser_conn, other.iid) == before_other  # another tenant untouched
    assert store.deleted and all(i == iid for _, i in store.deleted)  # its files, and only its
    row = await superuser_conn.fetchrow("SELECT status, data_deleted_at, owners_notified_at FROM institutions WHERE id = $1", iid)
    assert row["status"] == "ended" and row["data_deleted_at"] is not None and row["owners_notified_at"] is not None
    assert [m.to for m in mailer.outbox[sent:]] == [owner.email]
    actions = [r["action"] for r in await superuser_conn.fetch("SELECT action FROM audit_log WHERE institution_id = $1", iid)]
    assert actions.count("institution.data_deleted") == 1 and actions.count("institution.owners_notified") == 1
    # Rerun: nothing more, nobody told twice; the export is closed now.
    await purge_ended(panel_app.state.db, store, mailer)
    assert len(mailer.outbox) == sent + 1
    assert (await req(http, "POST", f"/{pid}/export/conversations", owner)).status_code in (403, 404)


class Down:
    async def send(self, message) -> None:
        raise ConnectionError("smtp down")


async def test_a_failed_notice_keeps_the_owners_until_it_is_sent(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, _, _ = await ready(panel_app, http, clock, superuser_conn)
    assert (await end(panel_app, http, clock, superuser_conn, pid))[0].status_code == 200
    await superuser_conn.execute("UPDATE institutions SET ended_at = ended_at - interval '29 days' WHERE id = $1", iid)
    await purge_ended(panel_app.state.db, Store(), Down())
    row = await superuser_conn.fetchrow("SELECT data_deleted_at, owners_notified_at FROM institutions WHERE id = $1", iid)
    assert row["data_deleted_at"] is not None and row["owners_notified_at"] is None
    assert await superuser_conn.fetchval("SELECT count(*) FROM memberships WHERE institution_id = $1", iid) == 1
    # The data is gone: the owner's export is closed even before the notice.
    assert (await req(http, "POST", f"/{pid}/export/conversations", owner)).status_code == 403
    mailer = panel_app.state.mailer
    sent = len(mailer.outbox)
    await purge_ended(panel_app.state.db, Store(), mailer)
    assert [m.to for m in mailer.outbox[sent:]] == [owner.email]
    assert await superuser_conn.fetchval("SELECT count(*) FROM memberships WHERE institution_id = $1", iid) == 0


async def test_a_row_left_behind_blocks_the_stamp(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, _, _, _ = await ready(panel_app, http, clock, superuser_conn)
    assert (await end(panel_app, http, clock, superuser_conn, pid))[0].status_code == 200
    await purge_institution(panel_app.state.db, iid)
    await superuser_conn.execute("INSERT INTO usage_reports (institution_id, period) VALUES ($1, '2026-11')", iid)
    with pytest.raises(RuntimeError):
        await stamp(panel_app.state.db, iid)
    assert await superuser_conn.fetchval("SELECT data_deleted_at FROM institutions WHERE id = $1", iid) is None


async def test_the_emptiness_check_covers_every_tenant_table(superuser_conn) -> None:
    tables = {row["relname"] for row in await superuser_conn.fetch(TENANT_TABLES_SQL)}
    assert set(CHECKED_EMPTY) == tables - KEPT - {"memberships"}


async def test_the_workers_skip_an_ended_institution(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, _, _, _ = await ready(panel_app, http, clock, superuser_conn)
    seeded = await seed_content(superuser_conn, iid, "Durdu")
    await superuser_conn.execute("UPDATE bots SET content_version = content_version + 1 WHERE institution_id = $1", iid)
    job = uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO jobs (id, public_id, institution_id, bot_id, document_version_id, kind, state, updated_at)"
        " VALUES ($1, $2, $3, $4, $5, 'ingest', 'queued', now() - interval '1 day')",
        job, "job_" + uuid.uuid4().hex[:22], iid, seeded.bot, seeded.version,
    )

    async def listed() -> tuple[set, set, set]:
        async with unscoped_session(panel_app.state.db) as s:
            vocab = {r[0] for r in (await s.execute(text("SELECT institution_id FROM stale_vocabularies(1000)"))).all()}
            profiles = {r[0] for r in (await s.execute(text("SELECT institution_id FROM stale_bot_profiles(1000, 'x')"))).all()}
            jobs = {r[1] for r in (await s.execute(text("SELECT * FROM jobs_due(interval '1 minute', 1000)"))).all()}
        return vocab, profiles, jobs

    assert all(iid in found for found in await listed())
    assert (await end(panel_app, http, clock, superuser_conn, pid))[0].status_code == 200
    await superuser_conn.execute("UPDATE jobs SET locked_until = NULL, updated_at = now() - interval '1 day' WHERE id = $1", job)
    assert not any(iid in found for found in await listed())
    # A message already queued for the job does not run it either.
    runner = JobRunner(panel_app.state.db, {}, RunPolicy(lease=timedelta(minutes=5), max_attempts=3, retry_base=timedelta(seconds=1)))
    assert await runner.run(iid, job) is None
    assert await superuser_conn.fetchval("SELECT attempts FROM jobs WHERE id = $1", job) == 0


async def test_an_institution_not_ended_is_never_purged(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _ = await ready(panel_app, http, clock, superuser_conn)
    await seed_content(superuser_conn, iid, "Aktif")
    before = await rows_of(superuser_conn, iid)
    with pytest.raises(RuntimeError):
        await purge_institution(panel_app.state.db, iid)
    assert await rows_of(superuser_conn, iid) == before


async def test_the_new_delete_grants_hold_only_for_an_ended_institution(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _ = await ready(panel_app, http, clock, superuser_conn)
    async with tenant_session(panel_app.state.db, iid) as s:
        gone = (await s.execute(text("DELETE FROM api_keys WHERE institution_id = :iid"), {"iid": iid})).rowcount
    assert gone == 0  # the restrictive policy hides every row of an active institution
    assert await superuser_conn.fetchval("SELECT count(*) FROM api_keys WHERE institution_id = $1", iid) == 1
