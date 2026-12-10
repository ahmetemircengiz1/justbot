# covers: SEC-045, SEC-050, SEC-051, ARC-030
"""Support access grants end to end: owners grant, staff read under the grant, owners are told."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import timedelta

import pytest

from app.providers.base import ProviderError, ProviderErrorKind
from tests.test_members import BASE, Member, audit, join, new_institution, req
from tests.test_panel_mfa import code_now, post as mfa_post
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)
from tests.test_platform_invites import Staff, gate_open, make_staff, refreshed  # noqa: F401  (fixture)

pytestmark = [pytest.mark.db, pytest.mark.redis]

SUPPORT = "/platform/api/support"
REASON = "Bot yanıtları boş geliyor, kayıtlara bakılacak."


async def staff_get(http, staff: Staff, path: str):
    return await http.get(SUPPORT + path, headers={**CSRF, **cookies(access=staff.access)})


async def grant(http, owner: Member, pid: str, staff: Staff, *, scope: str = "metadata", hours: int = 4, reason: str = REASON):
    return await req(http, "POST", f"/{pid}/support-grants", owner, {"staff_email": staff.email, "scope": scope, "hours": hours, "reason": reason})


async def setup(panel_app, http, clock, superuser_conn):
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    staff = await make_staff(panel_app, http, clock, superuser_conn, role="support")
    return iid, pid, owner, staff


def notices(panel_app, tag: str) -> list:
    return [m for m in panel_app.state.mailer.outbox if m.tag == tag]


async def test_staff_without_a_grant_get_404(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    assert_problem(await staff_get(http, staff, f"/institutions/{pid}/members"), 404)
    # Even platform admins need a grant: the platform role is not a data role.
    admin = await make_staff(panel_app, http, clock, superuser_conn, role="admin")
    assert_problem(await staff_get(http, admin, f"/institutions/{pid}/members"), 404)
    assert_problem(await staff_get(http, staff, "/institutions/inst_bogus/members"), 404)
    assert [a for a in await audit(superuser_conn, iid) if a[0] == "support.accessed"] == []


async def test_grant_access_audit_and_owner_notices(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    created = await grant(http, owner, pid, staff)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["staff_email"] == staff.email and body["active"] is True
    assert [m.to for m in notices(panel_app, "support_granted")] == [owner.email]

    mine = (await staff_get(http, staff, "/grants")).json()["items"]
    assert [g["id"] for g in mine] == [body["id"]] and mine[0]["institution_id"] == pid

    first = await staff_get(http, staff, f"/institutions/{pid}/members")
    assert first.status_code == 200, first.text
    assert [m["email"] for m in first.json()["items"]] == [owner.email]
    assert (await staff_get(http, staff, f"/institutions/{pid}/members")).status_code == 200
    # Every access is audited; the owner hears about it at most once an hour per grant.
    accessed = [a for a in await audit(superuser_conn, iid) if a[0] == "support.accessed"]
    assert len(accessed) == 2 and all(a[1] == "staff" and a[2] == body["id"] for a in accessed)
    assert len(notices(panel_app, "support_accessed")) == 1
    clock.advance(timedelta(hours=1, seconds=1))
    await panel_app.state.redis.delete("notify:support:" + body["id"])  # the hour passed (Redis TTL is wall-clock)
    await refreshed(http, staff, clock)
    assert (await staff_get(http, staff, f"/institutions/{pid}/members")).status_code == 200
    assert len(notices(panel_app, "support_accessed")) == 2

    await refreshed(http, owner, clock)
    listed = (await req(http, "GET", f"/{pid}/support-grants", owner)).json()["items"]
    assert [g["id"] for g in listed] == [body["id"]] and listed[0]["staff_email"] == staff.email


async def test_expired_and_revoked_grants_end_on_the_next_request(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    short = (await grant(http, owner, pid, staff, hours=1)).json()["id"]
    assert (await staff_get(http, staff, f"/institutions/{pid}/members")).status_code == 200
    clock.advance(timedelta(hours=1))
    await refreshed(http, staff, clock)
    await refreshed(http, owner, clock)
    assert_problem(await staff_get(http, staff, f"/institutions/{pid}/members"), 404)
    assert_problem(await req(http, "POST", f"/{pid}/support-grants/{short}/revoke", owner), 404)  # already over
    second = (await grant(http, owner, pid, staff)).json()["id"]
    assert (await staff_get(http, staff, f"/institutions/{pid}/members")).status_code == 200
    assert (await req(http, "POST", f"/{pid}/support-grants/{second}/revoke", owner)).status_code == 204
    assert_problem(await staff_get(http, staff, f"/institutions/{pid}/members"), 404)
    assert (await staff_get(http, staff, "/grants")).json()["items"] == []
    assert [m.to for m in notices(panel_app, "support_revoked")] == [owner.email]
    actions = [a[0] for a in await audit(superuser_conn, iid) if a[0].startswith("support.")]
    assert actions.count("support.granted") == 2 and actions.count("support.revoked") == 1


@pytest.mark.parametrize(
    "change",
    [{"hours": 73}, {"hours": 0}, {"scope": "everything"}, {"reason": "short"}, {"staff_email": "nobody@example.edu.tr"}],
)
async def test_bad_grants_are_refused(panel_app, http, clock, superuser_conn, gate_open, change) -> None:
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    body = {"staff_email": staff.email, "scope": "metadata", "hours": 4, "reason": REASON, **change}
    response = await req(http, "POST", f"/{pid}/support-grants", owner, body)
    assert response.status_code in (400, 422), response.text
    assert await superuser_conn.fetchval("SELECT count(*) FROM support_access_grants WHERE institution_id = $1", iid) == 0


async def test_the_database_refuses_a_grant_longer_than_72_hours(superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    import asyncpg

    with pytest.raises(asyncpg.CheckViolationError):
        await superuser_conn.execute(
            "INSERT INTO support_access_grants (id, public_id, institution_id, scope, reason, created_at, expires_at)"
            " VALUES ($1, $2, $3, 'metadata', $4, now(), now() + interval '72 hours 1 second')",
            uuid.uuid4(), "sag_" + "a" * 22, iid, REASON,
        )


async def test_only_owners_grant_and_granting_needs_a_recent_totp(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    assert_problem(await grant(http, editor, pid, staff), 403)
    assert_problem(await req(http, "GET", f"/{pid}/support-grants", editor), 403)
    # A member who is not staff is not a valid grantee; neither is the owner granting themself.
    not_staff = Staff(editor.user_id, editor.email, editor.secret, editor.access)
    assert_problem(await grant(http, owner, pid, not_staff), 400)
    await superuser_conn.execute("INSERT INTO platform_staff (user_id, role) VALUES ($1, 'support')", owner.user_id)
    assert_problem(await grant(http, owner, pid, Staff(owner.user_id, owner.email, owner.secret, owner.access)), 400)
    clock.advance(timedelta(minutes=11))
    refused = await grant(http, owner, pid, staff)
    assert_problem(refused, 403)
    assert refused.json()["code"] == "step_up_required"
    stepped = await mfa_post(http, "/step-up", owner.access, {"code": code_now(owner.secret, clock)})
    assert stepped.status_code == 204, stepped.text
    assert (await grant(http, owner, pid, staff)).status_code == 201


async def test_a_grant_is_for_one_institution_and_one_staff_member(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    other_staff = await make_staff(panel_app, http, clock, superuser_conn, role="support")
    assert (await grant(http, owner, pid, staff)).status_code == 201
    assert_problem(await staff_get(http, staff, f"/institutions/{other_pid}/members"), 404)
    assert_problem(await staff_get(http, other_staff, f"/institutions/{pid}/members"), 404)
    # The owner of one institution cannot see the grants of another.
    other_owner = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    assert (await req(http, "GET", f"/{other_pid}/support-grants", other_owner)).json()["items"] == []
    assert_problem(await req(http, "GET", f"/{pid}/support-grants", other_owner), 404)


async def test_an_unsent_access_notice_refuses_the_access(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    assert (await grant(http, owner, pid, staff)).status_code == 201
    panel_app.state.mailer.injection.fail_with = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-mailer")
    try:
        assert_problem(await staff_get(http, staff, f"/institutions/{pid}/members"), 503)
    finally:
        panel_app.state.mailer.injection.fail_with = None
    assert [a for a in await audit(superuser_conn, iid) if a[0] == "support.accessed"] == []
    # The notice is due again on the next try, and only then the data is given.
    assert (await staff_get(http, staff, f"/institutions/{pid}/members")).status_code == 200
    assert len(notices(panel_app, "support_accessed")) == 1


async def test_revocation_waits_for_a_running_read(panel_app, http, clock, superuser_conn, gate_open) -> None:
    """The grant is share-locked in the data transaction: a revocation that commits first ends access."""
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    gid = (await grant(http, owner, pid, staff)).json()["id"]
    assert (await staff_get(http, staff, f"/institutions/{pid}/members")).status_code == 200
    for _ in range(3):
        results = await asyncio.gather(
            staff_get(http, staff, f"/institutions/{pid}/members"),
            staff_get(http, staff, f"/institutions/{pid}/members"),
            req(http, "POST", f"/{pid}/support-grants/{gid}/revoke", owner),
        )
        # 503: the other read raced the first access notice of a fresh grant (never 500, never data first).
        assert all(r.status_code in (200, 404, 503) for r in results[:2]), [r.text for r in results]
        assert results[2].status_code in (204, 404)
        gid = (await grant(http, owner, pid, staff)).json()["id"] if results[2].status_code == 204 else gid
    await req(http, "POST", f"/{pid}/support-grants/{gid}/revoke", owner)
    assert_problem(await staff_get(http, staff, f"/institutions/{pid}/members"), 404)


async def test_database_policies_for_grants_and_staff_lookups(panel_app, http, clock, superuser_conn, gate_open, app_db) -> None:
    """Migration 007: staff read only their own grants and only without a tenant; the lookups
    answer only an owner of the session's institution."""
    from sqlalchemy import text

    from app.db import tenant_session, user_session

    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    other_owner = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    other_staff = await make_staff(panel_app, http, clock, superuser_conn, role="support")
    assert (await grant(http, owner, pid, staff)).status_code == 201
    assert (await req(http, "POST", f"/{other_pid}/support-grants", other_owner, {"staff_email": other_staff.email, "scope": "content", "hours": 2, "reason": REASON})).status_code == 201

    async with user_session(app_db, staff.user_id) as s:
        mine = (await s.execute(text("SELECT institution_id FROM support_access_grants"))).scalars().all()
    assert mine == [iid]
    async with tenant_session(app_db, other_iid, user_id=staff.user_id) as s:
        seen = (await s.execute(text("SELECT staff_user_id FROM support_access_grants"))).scalars().all()
    assert seen == [other_staff.user_id]  # tenant policy only: the staff policy does not widen it

    lookup = text("SELECT support_staff_lookup(:e)")
    reverse = text("SELECT support_staff_email(:u)")
    async with tenant_session(app_db, iid, user_id=owner.user_id) as s:
        assert (await s.execute(lookup, {"e": staff.email})).scalar() == staff.user_id
        assert (await s.execute(lookup, {"e": owner.email})).scalar() is None  # not staff
        assert (await s.execute(reverse, {"u": staff.user_id})).scalar() == staff.email
        assert (await s.execute(reverse, {"u": other_staff.user_id})).scalar() is None  # no grant here
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    async with tenant_session(app_db, iid, user_id=editor.user_id) as s:
        assert (await s.execute(lookup, {"e": staff.email})).scalar() is None
        assert (await s.execute(reverse, {"u": staff.user_id})).scalar() is None
    async with tenant_session(app_db, other_iid, user_id=owner.user_id) as s:  # owner elsewhere, not here
        assert (await s.execute(lookup, {"e": staff.email})).scalar() is None
        assert (await s.execute(reverse, {"u": staff.user_id})).scalar() is None


# --- review regressions -------------------------------------------------------------------------------------------


async def test_no_read_slips_through_while_the_first_notice_is_pending(panel_app, http, clock, superuser_conn, gate_open) -> None:
    """Regression: a second request saw the marker of a notice that then failed and read the data."""
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    gid = (await grant(http, owner, pid, staff)).json()["id"]
    panel_app.state.mailer.injection.delay_s = 0.3
    panel_app.state.mailer.injection.fail_with = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-mailer")
    try:
        results = await asyncio.gather(*(staff_get(http, staff, f"/institutions/{pid}/members") for _ in range(4)))
    finally:
        panel_app.state.mailer.injection.delay_s = 0.0
        panel_app.state.mailer.injection.fail_with = None
    assert [r.status_code for r in results] == [503] * 4
    assert [a for a in await audit(superuser_conn, iid) if a[0] == "support.accessed"] == []
    assert await panel_app.state.redis.get("notify:support:" + gid) is None


@pytest.mark.parametrize("failure", ["mailer_bug", "cancelled"])
async def test_an_unfinished_notice_never_leaves_the_marker_set(panel_app, http, clock, superuser_conn, gate_open, failure) -> None:
    """Regression: only ProviderError cleared the marker; any other failure left an hour of silent access."""
    from app.services.identity.members import TenantPrincipal  # noqa: F401
    from app.services.identity.invites import Actor

    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    gid = (await grant(http, owner, pid, staff)).json()["id"]
    mailer = panel_app.state.mailer
    original = mailer.send

    async def broken(message):
        if failure == "cancelled":
            raise asyncio.CancelledError
        raise ValueError("unexpected mailer bug")

    mailer.send = broken
    service = panel_app.state.support
    actor = Actor(staff.user_id, await superuser_conn.fetchval("SELECT public_id FROM users WHERE id = $1", staff.user_id), "staff")
    try:
        expected = asyncio.CancelledError if failure == "cancelled" else Exception
        with pytest.raises(expected):
            async with service.open_support_session(actor, pid, "metadata", "members", ip_hash=None):
                pass
    finally:
        mailer.send = original
    assert await panel_app.state.redis.get("notify:support:" + gid) is None
    assert (await staff_get(http, staff, f"/institutions/{pid}/members")).status_code == 200
    assert len(notices(panel_app, "support_accessed")) == 1


async def test_grants_stop_working_when_the_institution_is_not_active(panel_app, http, clock, superuser_conn, gate_open) -> None:
    """Regression: owners of a suspended institution cannot reach the panel, but staff kept using grants."""
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    gid = (await grant(http, owner, pid, staff)).json()["id"]
    await superuser_conn.execute("UPDATE institutions SET status = 'suspended' WHERE id = $1", iid)
    assert_problem(await staff_get(http, staff, f"/institutions/{pid}/members"), 404)
    # Revoking still works in the service whatever the status (narrowing access is always allowed).
    from app.services.identity.members import TenantPrincipal

    ctx = TenantPrincipal(None, owner.user_id, owner.public_id, iid, pid, "owner")  # type: ignore[arg-type]
    await panel_app.state.support.revoke(ctx, gid, ip_hash=None)
    await superuser_conn.execute("UPDATE institutions SET status = 'active' WHERE id = $1", iid)
    assert_problem(await staff_get(http, staff, f"/institutions/{pid}/members"), 404)


async def test_a_support_session_cannot_write(panel_app, http, clock, superuser_conn, gate_open) -> None:
    """Hardening from review: the scope is enforced in code, so the session itself is read only."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from app.services.identity.invites import Actor

    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    assert (await grant(http, owner, pid, staff)).status_code == 201
    actor = Actor(staff.user_id, await superuser_conn.fetchval("SELECT public_id FROM users WHERE id = $1", staff.user_id), "staff")
    with pytest.raises(DBAPIError, match="read-only"):
        async with panel_app.state.support.open_support_session(actor, pid, "metadata", "members", ip_hash=None) as ctx:
            await ctx.session.execute(text("UPDATE memberships SET role = 'owner' WHERE institution_id = :i"), {"i": iid})
    assert [a for a in await audit(superuser_conn, iid) if a[0] == "support.accessed"] == []  # rolled back with it
    assert await superuser_conn.fetchval("SELECT count(*) FROM memberships WHERE institution_id = $1 AND role = 'owner'", iid) == 1


async def test_support_member_list_pages_with_a_bound_cursor(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    for _ in range(2):
        await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    assert (await grant(http, owner, pid, staff)).status_code == 201
    seen, cursor = [], None
    while True:
        page = (await staff_get(http, staff, f"/institutions/{pid}/members?limit=2" + (f"&cursor={cursor}" if cursor else ""))).json()
        seen += [m["id"] for m in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 3
    first = (await staff_get(http, staff, f"/institutions/{pid}/members?limit=1")).json()["next_cursor"]
    assert_problem(await req(http, "GET", f"/{pid}/support-grants?cursor={first}", owner), 400)  # bound to its list


async def test_a_metadata_session_reads_no_document_content_at_the_database(panel_app, http, clock, superuser_conn, gate_open) -> None:
    """The scope is also a policy condition: opened for metadata, content tables read as empty."""
    from sqlalchemy import text

    from app.services.identity.invites import Actor
    from tests.content_seed import seed_content

    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    await seed_content(superuser_conn, iid, "scope")
    assert (await grant(http, owner, pid, staff, scope="content")).status_code == 201
    actor = Actor(staff.user_id, await superuser_conn.fetchval("SELECT public_id FROM users WHERE id = $1", staff.user_id), "staff")
    tables = ("bots", "sources", "documents", "jobs", "document_versions", "chunks")

    async def counts(scope: str) -> dict[str, int]:
        async with panel_app.state.support.open_support_session(actor, pid, scope, "documents", ip_hash=None) as ctx:
            return {t: (await ctx.session.execute(text(f"SELECT count(*) FROM {t}"))).scalar_one() for t in tables}  # noqa: S608

    assert await counts("metadata") == {"bots": 1, "sources": 1, "documents": 1, "jobs": 1, "document_versions": 0, "chunks": 0}
    assert await counts("content") == dict.fromkeys(tables, 1)
    # The audit trail and the context name the scope in effect, and the grant behind it.
    rows = await superuser_conn.fetch(
        "SELECT metadata FROM audit_log WHERE institution_id = $1 AND action = 'support.accessed' ORDER BY chain_index", iid
    )
    assert [(json.loads(r["metadata"])["scope"], json.loads(r["metadata"])["grant_scope"]) for r in rows] == [("metadata", "content"), ("content", "content")]
    async with panel_app.state.support.open_support_session(actor, pid, "metadata", "documents", ip_hash=None) as ctx:
        assert ctx.scope == "metadata"


async def test_content_fails_closed_for_a_staff_session_opened_any_other_way(panel_app, http, clock, superuser_conn, gate_open, app_db) -> None:
    """Without a support scope, only members (and sessions without a user, i.e. workers) read content."""
    from sqlalchemy import text

    from app.db import tenant_session
    from tests.content_seed import seed_content

    iid, pid, owner, staff = await setup(panel_app, http, clock, superuser_conn)
    await seed_content(superuser_conn, iid, "fence")
    assert (await grant(http, owner, pid, staff, scope="content")).status_code == 201

    async def chunks(user_id) -> int:
        async with tenant_session(app_db, iid, user_id=user_id) as s:
            return (await s.execute(text("SELECT count(*) FROM chunks"))).scalar_one()

    assert await chunks(staff.user_id) == 0  # a grant alone opens nothing outside open_support_session
    assert await chunks(owner.user_id) == 1
    assert await chunks(None) == 1
