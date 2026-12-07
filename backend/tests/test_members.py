# covers: SEC-002, SEC-045, SEC-049, API-061
"""Roles and members end to end: real Postgres and Redis, real sessions, frozen clock."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import timedelta

import httpx
import pytest

from tests.test_panel_login import make_account
from tests.test_panel_mfa import code_now, enroll, post as mfa_post
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]

BASE = "/admin/api/institutions"


@dataclass
class Member:
    user_id: uuid.UUID
    public_id: str
    email: str
    secret: bytes
    access: str


async def new_institution(superuser_conn, status: str = "active") -> tuple[uuid.UUID, str]:
    iid = uuid.uuid4()
    public_id = "inst_" + uuid.uuid4().hex[:22]
    await superuser_conn.execute(
        "INSERT INTO institutions (id, public_id, name, slug, status, allowed_email_domains) VALUES ($1, $2, 'Uni', $3, $4, '{example.edu.tr}')",
        iid,
        public_id,
        f"m-{iid.hex[:12]}",
        status,
    )
    return iid, public_id


async def join(panel_app, http, clock, superuser_conn, institution: uuid.UUID, role: str) -> Member:
    uid, email = await make_account(panel_app)
    secret, _, access = await enroll(http, email, clock)
    await superuser_conn.execute(
        "INSERT INTO memberships (id, institution_id, user_id, role) VALUES ($1, $2, $3, $4)", uuid.uuid4(), institution, uid, role
    )
    public_id = await superuser_conn.fetchval("SELECT public_id FROM users WHERE id = $1", uid)
    return Member(uid, public_id, email, secret, access)


async def add_membership(superuser_conn, institution: uuid.UUID, member: Member, role: str) -> None:
    await superuser_conn.execute(
        "INSERT INTO memberships (id, institution_id, user_id, role) VALUES ($1, $2, $3, $4)", uuid.uuid4(), institution, member.user_id, role
    )


async def req(http: httpx.AsyncClient, method: str, path: str, who: Member, body: dict | None = None) -> httpx.Response:
    return await http.request(method, BASE + path, json=body, headers={**CSRF, **cookies(access=who.access)})


async def role_of(superuser_conn, institution: uuid.UUID, member: Member) -> str | None:
    return await superuser_conn.fetchval(
        "SELECT role FROM memberships WHERE institution_id = $1 AND user_id = $2", institution, member.user_id
    )


async def audit(superuser_conn, institution: uuid.UUID) -> list[tuple[str, str, str]]:
    rows = await superuser_conn.fetch(
        "SELECT action, actor_type, target FROM audit_log WHERE institution_id = $1 ORDER BY chain_index", institution
    )
    return [(r["action"], r["actor_type"], r["target"]) for r in rows]


# --- the role matrix (SEC-049) ------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "editor", "viewer"])
async def test_role_matrix_for_member_management(panel_app, http, clock, superuser_conn, role) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    caller = owner if role == "owner" else await join(panel_app, http, clock, superuser_conn, iid, role)
    target = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    allowed = role == "owner"

    def expect(response: httpx.Response, ok: int) -> None:
        if allowed:
            assert response.status_code == ok, response.text
        else:
            assert_problem(response, 403)

    expect(await req(http, "GET", f"/{pid}/members", caller), 200)
    expect(await req(http, "GET", f"/{pid}/invites", caller), 200)
    expect(await req(http, "POST", f"/{pid}/invites", caller, {"email": f"new-{uuid.uuid4().hex[:8]}@example.edu.tr", "role": "editor"}), 201)
    expect(await req(http, "POST", f"/{pid}/members/{target.public_id}/role", caller, {"role": "editor"}), 200)
    expect(await req(http, "POST", f"/{pid}/members/{target.public_id}/remove", caller, {"confirm_email": target.email}), 204)
    assert (await role_of(superuser_conn, iid, target)) == (None if allowed else "viewer")
    # Everyone sees their own institutions, with their role.
    mine = (await http.get(BASE, headers=cookies(access=caller.access))).json()["items"]
    assert [(i["id"], i["role"]) for i in mine] == [(pid, role)]


async def test_member_list_shows_members_of_this_institution_only(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, _ = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    stranger = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    items = (await req(http, "GET", f"/{pid}/members", owner)).json()["items"]
    assert {i["id"] for i in items} == {owner.public_id, editor.public_id}
    assert stranger.public_id not in {i["id"] for i in items}
    assert [i["is_me"] for i in items if i["id"] == owner.public_id] == [True]
    assert all(i["totp_enabled"] for i in items)


# --- foreign ids are 404 (SEC-002) ---------------------------------------------------------------


async def test_foreign_and_malformed_ids_are_404(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    outsider = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    # Another institution's member, through my institution.
    assert_problem(await req(http, "POST", f"/{pid}/members/{outsider.public_id}/role", owner, {"role": "viewer"}), 404)
    assert_problem(await req(http, "POST", f"/{pid}/members/{outsider.public_id}/remove", owner, {"confirm_email": outsider.email}), 404)
    # An institution I am not a member of: 404, never 403.
    assert_problem(await req(http, "GET", f"/{other_pid}/members", owner), 404)
    assert_problem(await req(http, "GET", "/inst_0000000000000000000000/members", owner), 404)
    assert_problem(await req(http, "GET", "/not-an-id/members", owner), 404)
    assert_problem(await req(http, "POST", f"/{pid}/members/usr_x/role", owner, {"role": "viewer"}), 404)
    assert_problem(await req(http, "POST", f"/{pid}/invites/inv_0000000000000000000000/revoke", owner), 404)
    assert await role_of(superuser_conn, other_iid, outsider) == "owner"


# --- last owner (SEC-049) ------------------------------------------------------------------------------


async def test_last_owner_guard(panel_app, http, clock, superuser_conn) -> None:
    """Two owners demote each other at the same moment: at least one owner remains."""
    for _ in range(3):
        iid, pid = await new_institution(superuser_conn)
        a = await join(panel_app, http, clock, superuser_conn, iid, "owner")
        b = await join(panel_app, http, clock, superuser_conn, iid, "owner")
        results = await asyncio.gather(
            req(http, "POST", f"/{pid}/members/{b.public_id}/role", a, {"role": "editor"}),
            req(http, "POST", f"/{pid}/members/{a.public_id}/role", b, {"role": "editor"}),
        )
        owners = await superuser_conn.fetchval(
            "SELECT count(*) FROM memberships WHERE institution_id = $1 AND role = 'owner'", iid
        )
        assert owners == 1
        assert sorted(r.status_code for r in results)[0] == 200
        loser = sorted(results, key=lambda r: r.status_code)[1]
        assert loser.status_code in (403, 409)  # demoted first (403) or the last owner (409)


async def test_last_owner_cannot_demote_or_remove_themself(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    demote = await req(http, "POST", f"/{pid}/members/{owner.public_id}/role", owner, {"role": "viewer"})
    assert_problem(demote, 409)
    assert demote.json()["code"] == "last_owner"
    remove = await req(http, "POST", f"/{pid}/members/{owner.public_id}/remove", owner, {"confirm_email": owner.email})
    assert remove.json()["code"] == "last_owner"
    # With a second owner, stepping down is fine.
    second = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    assert (await req(http, "POST", f"/{pid}/members/{owner.public_id}/role", owner, {"role": "viewer"})).status_code == 200
    assert await role_of(superuser_conn, iid, second) == "owner"


async def test_concurrent_removal_and_demotion_keep_an_owner(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    a = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    b = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    await asyncio.gather(
        req(http, "POST", f"/{pid}/members/{b.public_id}/remove", a, {"confirm_email": b.email}),
        req(http, "POST", f"/{pid}/members/{a.public_id}/remove", b, {"confirm_email": a.email}),
    )
    assert await superuser_conn.fetchval("SELECT count(*) FROM memberships WHERE institution_id = $1 AND role = 'owner'", iid) == 1


# --- authority is read on every request -------------------------------------------------------------------


async def test_demotion_takes_effect_on_the_next_request(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    a = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    b = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    assert (await req(http, "GET", f"/{pid}/members", b)).status_code == 200
    assert (await req(http, "POST", f"/{pid}/members/{b.public_id}/role", a, {"role": "viewer"})).status_code == 200
    # Same access token, no refresh: the next request already sees the new role.
    assert_problem(await req(http, "GET", f"/{pid}/members", b), 403)
    assert (await req(http, "POST", f"/{pid}/members/{a.public_id}/remove", b, {"confirm_email": a.email})).status_code == 403
    assert (await req(http, "POST", f"/{pid}/members/{b.public_id}/remove", a, {"confirm_email": b.email})).status_code == 204
    assert_problem(await req(http, "GET", f"/{pid}/members", b), 404)
    assert (await http.get(BASE, headers=cookies(access=b.access))).json()["items"] == []


async def test_suspended_institution_closes_the_panel_for_its_members(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    assert (await req(http, "GET", f"/{pid}/members", owner)).status_code == 200
    await superuser_conn.execute("UPDATE institutions SET status = 'suspended' WHERE id = $1", iid)
    assert_problem(await req(http, "GET", f"/{pid}/members", owner), 403)
    listed = (await http.get(BASE, headers=cookies(access=owner.access))).json()["items"]
    assert listed[0]["status"] == "suspended"


# --- step-up and confirmation (SEC-045, API-061) ------------------------------------------------------------


async def test_sensitive_member_actions_need_a_recent_totp(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    target = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    clock.advance(timedelta(minutes=11))
    for response in (
        await req(http, "POST", f"/{pid}/members/{target.public_id}/role", owner, {"role": "editor"}),
        await req(http, "POST", f"/{pid}/members/{target.public_id}/remove", owner, {"confirm_email": target.email}),
        await req(http, "POST", f"/{pid}/invites", owner, {"email": "boss@example.edu.tr", "role": "owner"}),
    ):
        assert_problem(response, 403)
        assert response.json()["code"] == "step_up_required"
    # Reads and non-owner invites do not need it.
    assert (await req(http, "GET", f"/{pid}/members", owner)).status_code == 200
    assert (await req(http, "POST", f"/{pid}/invites", owner, {"email": f"ed-{uuid.uuid4().hex[:6]}@example.edu.tr", "role": "editor"})).status_code == 201
    assert (await mfa_post(http, "/step-up", owner.access, {"code": code_now(owner.secret, clock)})).status_code == 204
    assert (await req(http, "POST", f"/{pid}/members/{target.public_id}/role", owner, {"role": "editor"})).status_code == 200


async def test_removal_needs_the_member_email_typed(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    target = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    assert_problem(await req(http, "POST", f"/{pid}/members/{target.public_id}/remove", owner, {"confirm_email": owner.email}), 400)
    assert await role_of(superuser_conn, iid, target) == "editor"
    upper = target.email.upper()
    assert (await req(http, "POST", f"/{pid}/members/{target.public_id}/remove", owner, {"confirm_email": f" {upper} "})).status_code == 204


# --- invites from the panel, audit -------------------------------------------------------------------------------


async def test_owner_invites_and_revokes_with_an_audit_trail(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    target = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    created = await req(http, "POST", f"/{pid}/invites", owner, {"email": "Ed@EXAMPLE.edu.tr", "role": "editor"})
    assert created.status_code == 201
    invite = created.json()
    assert invite["email"] == "Ed@example.edu.tr" and invite["role"] == "editor"
    mail = panel_app.state.mailer.outbox[-1]
    assert mail.to == "Ed@example.edu.tr" and "Editör" in mail.text
    assert_problem(await req(http, "POST", f"/{pid}/invites", owner, {"email": "x@gmail.com", "role": "editor"}), 400)
    listed = (await req(http, "GET", f"/{pid}/invites", owner)).json()["items"]
    assert [i["id"] for i in listed] == [invite["id"]]
    assert (await req(http, "POST", f"/{pid}/invites/{invite['id']}/revoke", owner)).status_code == 204
    assert (await req(http, "GET", f"/{pid}/invites", owner)).json()["items"] == []
    assert_problem(await req(http, "POST", f"/{pid}/invites/{invite['id']}/revoke", owner), 404)
    await req(http, "POST", f"/{pid}/members/{target.public_id}/role", owner, {"role": "editor"})
    await req(http, "POST", f"/{pid}/members/{target.public_id}/remove", owner, {"confirm_email": target.email})
    assert await audit(superuser_conn, iid) == [
        ("invite.created", "user", invite["id"]),
        ("invite.revoked", "user", invite["id"]),
        ("member.role_changed", "user", target.public_id),
        ("member.removed", "user", target.public_id),
    ]


async def test_a_demoted_owner_cannot_finish_an_invite(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    """The owner check is repeated under the institution lock when the invite is stored."""
    iid, pid = await new_institution(superuser_conn)
    a = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    await join(panel_app, http, clock, superuser_conn, iid, "owner")
    mailer = panel_app.state.mailer
    real_send = mailer.send

    async def send_then_demote(message) -> None:
        await real_send(message)
        await superuser_conn.execute("UPDATE memberships SET role = 'viewer' WHERE user_id = $1", a.user_id)

    monkeypatch.setattr(mailer, "send", send_then_demote)
    response = await req(http, "POST", f"/{pid}/invites", a, {"email": "late@example.edu.tr", "role": "editor"})
    assert_problem(response, 403)
    assert await superuser_conn.fetchval("SELECT count(*) FROM invites WHERE email = 'late@example.edu.tr'") == 0


# --- database policy (migration 006) --------------------------------------------------------------------------------


async def test_members_see_only_their_own_institutions(panel_app, http, clock, superuser_conn, app_db) -> None:
    from sqlalchemy import text

    from app.db import tenant_session, user_session

    iid, _ = await new_institution(superuser_conn)
    other_iid, _ = await new_institution(superuser_conn)
    member = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    async with user_session(app_db, member.user_id) as s:
        ids = {r[0] for r in (await s.execute(text("SELECT id FROM institutions"))).all()}
    assert ids == {iid}
    async with tenant_session(app_db, other_iid, user_id=member.user_id) as s:
        ids = {r[0] for r in (await s.execute(text("SELECT id FROM institutions"))).all()}
    assert ids == {other_iid}  # the tenant policy only; the member policy does not widen it


async def test_one_account_acts_in_each_institution_with_its_own_role(panel_app, http, clock, superuser_conn) -> None:
    first, first_pid = await new_institution(superuser_conn)
    second, second_pid = await new_institution(superuser_conn)
    person = await join(panel_app, http, clock, superuser_conn, first, "owner")
    await add_membership(superuser_conn, second, person, "viewer")
    mine = {i["id"]: i["role"] for i in (await http.get(BASE, headers=cookies(access=person.access))).json()["items"]}
    assert mine == {first_pid: "owner", second_pid: "viewer"}
    assert (await req(http, "GET", f"/{first_pid}/members", person)).status_code == 200
    assert_problem(await req(http, "GET", f"/{second_pid}/members", person), 403)


# --- review regressions -------------------------------------------------------------------------------------------


async def _invite_token(panel_app, http, owner: Member, pid: str, email: str, role: str) -> str:
    import re

    created = await req(http, "POST", f"/{pid}/invites", owner, {"email": email, "role": role})
    assert created.status_code == 201, created.text
    message = [m for m in panel_app.state.mailer.outbox if m.to == email][-1]
    return re.search(r"/invite#([A-Za-z0-9_-]{43})", message.text).group(1)


@pytest.mark.parametrize("action", ["demote", "remove"])
async def test_losing_the_owner_role_voids_the_invites_one_sent(panel_app, http, clock, superuser_conn, action) -> None:
    """Regression: an owner invite to a second address handed the role back after a demotion."""
    from tests.test_platform_invites import accept

    iid, pid = await new_institution(superuser_conn)
    a = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    b = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    backdoor = await _invite_token(panel_app, http, a, pid, f"a-alt-{uuid.uuid4().hex[:6]}@example.edu.tr", "owner")
    kept = await _invite_token(panel_app, http, b, pid, f"b-ed-{uuid.uuid4().hex[:6]}@example.edu.tr", "editor")
    if action == "demote":
        assert (await req(http, "POST", f"/{pid}/members/{a.public_id}/role", b, {"role": "viewer"})).status_code == 200
    else:
        assert (await req(http, "POST", f"/{pid}/members/{a.public_id}/remove", b, {"confirm_email": a.email})).status_code == 204
    assert_problem(await accept(http, backdoor), 404)
    assert (await accept(http, kept)).status_code == 201  # other owners' invites are untouched
    last = (await audit(superuser_conn, iid))[-1]
    meta = await superuser_conn.fetchval(
        "SELECT metadata->>'invites_revoked' FROM audit_log WHERE institution_id = $1 ORDER BY chain_index DESC OFFSET 1 LIMIT 1", iid
    )
    assert last[0] == "invite.accepted" and meta == "1"


async def test_removal_confirmation_accepts_the_unicode_form_of_the_address(panel_app, http, clock, superuser_conn) -> None:
    """Regression: an IDNA domain is stored in ASCII form; the typed Unicode form must match it."""
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    uid = uuid.uuid4()
    public_id = "usr_" + uuid.uuid4().hex[:22]
    stored = f"ali-{uid.hex[:6]}@xn--ni-wka.edu.tr"
    await superuser_conn.execute(
        "INSERT INTO users (id, public_id, email, password_hash, email_verified_at) VALUES ($1, $2, $3, 'h', now())", uid, public_id, stored
    )
    await superuser_conn.execute(
        "INSERT INTO memberships (id, institution_id, user_id, role) VALUES ($1, $2, $3, 'viewer')", uuid.uuid4(), iid, uid
    )
    typed = stored.replace("xn--ni-wka", "üni")
    assert (await req(http, "POST", f"/{pid}/members/{public_id}/remove", owner, {"confirm_email": typed})).status_code == 204


async def test_expired_invites_cannot_be_revoked(panel_app, http, clock, superuser_conn) -> None:
    """Regression: an expired invite (hidden from the list) still answered 204 and was audited."""
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    created = await req(http, "POST", f"/{pid}/invites", owner, {"email": f"exp-{uuid.uuid4().hex[:6]}@example.edu.tr", "role": "viewer"})
    invite_id = created.json()["id"]
    await superuser_conn.execute(
        "UPDATE invites SET created_at = created_at - interval '73 hours', expires_at = expires_at - interval '73 hours' WHERE public_id = $1",
        invite_id,
    )
    assert (await req(http, "GET", f"/{pid}/invites", owner)).json()["items"] == []
    assert_problem(await req(http, "POST", f"/{pid}/invites/{invite_id}/revoke", owner), 404)
    assert [a for a in await audit(superuser_conn, iid) if a[0] == "invite.revoked"] == []


async def test_member_and_invite_lists_page_with_signed_cursors(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    other_owner = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    for _ in range(3):
        await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    seen, cursor = [], None
    while True:
        page = (await req(http, "GET", f"/{pid}/members?limit=2" + (f"&cursor={cursor}" if cursor else ""), owner)).json()
        seen += [m["id"] for m in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 4
    first = (await req(http, "GET", f"/{pid}/members?limit=1", owner)).json()["next_cursor"]
    # A cursor is bound to its list: not valid for another institution's members, nor for invites.
    assert_problem(await req(http, "GET", f"/{other_pid}/members?cursor={first}", other_owner), 400)
    assert_problem(await req(http, "GET", f"/{pid}/invites?cursor={first}", owner), 400)
    assert_problem(await req(http, "GET", f"/{pid}/members?cursor=garbage", owner), 400)
