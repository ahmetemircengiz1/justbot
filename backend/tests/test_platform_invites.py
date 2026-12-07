# covers: SEC-040, SEC-041, SEC-045, SEC-050, ARC-030, API-006
"""Platform gate, institution lifecycle and invites end to end: real Postgres, Redis, frozen clock."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta

import httpx
import pytest

from app.providers.base import ProviderError, ProviderErrorKind
from app.security.panel_auth import ACCESS_COOKIE, REFRESH_COOKIE
from app.security.platform_auth import parse_networks
from tests.test_panel_login import PASSWORD, make_account
from tests.test_panel_mfa import code_now, enroll, post as mfa_post
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookie_value,
    cookies,
    http,
    make_user,
    panel_app,
    set_cookies,
    start,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]

PLATFORM = "/platform/api"
INVITES = "/admin/api/invites"
CLIENT_NETWORK = "198.51.100.0/24"  # the test client's address is 198.51.100.20
TOKEN_IN_MAIL = re.compile(r"/invite#([A-Za-z0-9_-]{43})")


@dataclass
class Staff:
    user_id: uuid.UUID
    email: str
    secret: bytes
    access: str


@pytest.fixture
def gate_open(panel_app):
    panel_app.state.platform_networks = parse_networks([CLIENT_NETWORK])


def domain() -> str:
    return f"u{uuid.uuid4().hex[:10]}.edu.tr"


async def make_staff(panel_app, http, clock, superuser_conn, role: str = "admin") -> Staff:
    uid, email = await make_account(panel_app)
    secret, _, access = await enroll(http, email, clock)
    await superuser_conn.execute("INSERT INTO platform_staff (user_id, role) VALUES ($1, $2)", uid, role)
    return Staff(uid, email, secret, access)


async def call(http: httpx.AsyncClient, method: str, path: str, access: str | None, body: dict | None = None, **kw):
    headers = {**CSRF, **(cookies(access=access) if access else {})}
    return await http.request(method, PLATFORM + path, json=body, headers=headers, **kw)


async def active_institution(http, staff: Staff, domains: list[str]) -> str:
    slug = f"uni-{uuid.uuid4().hex[:12]}"
    created = await call(http, "POST", "/institutions", staff.access, {"name": "Test Üniversitesi", "slug": slug, "allowed_email_domains": domains})
    assert created.status_code == 201, created.text
    public_id = created.json()["id"]
    assert (await call(http, "POST", f"/institutions/{public_id}/activate", staff.access)).status_code == 200
    return public_id


def last_token(panel_app, to: str) -> str:
    message = [m for m in panel_app.state.mailer.outbox if m.to == to][-1]
    found = TOKEN_IN_MAIL.search(message.text)
    assert found, "invite mail carries no link"
    return found.group(1)


async def invite_owner(http, panel_app, staff: Staff, institution: str, email: str) -> str:
    response = await call(http, "POST", f"/institutions/{institution}/owner-invites", staff.access, {"email": email})
    assert response.status_code == 201, response.text
    return last_token(panel_app, email)


async def accept(http, token: str, password: str = PASSWORD) -> httpx.Response:
    return await http.post(f"{INVITES}/accept", json={"token": token, "password": password}, headers=CSRF)


async def audit_actions(superuser_conn, institution_public_id: str) -> list[str]:
    rows = await superuser_conn.fetch(
        """SELECT a.action FROM audit_log a JOIN institutions i ON i.id = a.institution_id
            WHERE i.public_id = $1 ORDER BY a.chain_index""",
        institution_public_id,
    )
    return [r["action"] for r in rows]


# --- the gate ---------------------------------------------------------------------------


async def test_platform_api_is_404_outside_the_allowlist(panel_app, http, clock, superuser_conn) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    # Default: empty allowlist, closed for everyone, even a valid admin session.
    assert_problem(await call(http, "GET", "/institutions", staff.access), 404)
    panel_app.state.platform_networks = parse_networks(["203.0.113.0/24"])
    assert_problem(await call(http, "GET", "/institutions", staff.access), 404)
    # A CSRF failure outside the allowlist is a 404 as well, not a 403 that reveals the gate.
    bare = await http.post(PLATFORM + "/institutions", json={}, headers=cookies(access=staff.access))
    assert_problem(bare, 404)
    panel_app.state.platform_networks = parse_networks([CLIENT_NETWORK])
    assert (await call(http, "GET", "/institutions", staff.access)).status_code == 200


async def test_non_staff_and_half_signed_in_staff_get_404(panel_app, http, clock, superuser_conn, gate_open) -> None:
    assert_problem(await call(http, "GET", "/institutions", None), 404)
    _, email = await make_account(panel_app)
    _, _, member_access = await enroll(http, email, clock)
    assert_problem(await call(http, "GET", "/institutions", member_access), 404)
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    clock.advance(timedelta(seconds=30))
    pending = await http.post("/admin/api/auth/login", json={"email": staff.email, "password": PASSWORD}, headers=CSRF)
    pending_access = cookie_value(set_cookies(pending)[ACCESS_COOKIE])
    assert_problem(await call(http, "GET", "/institutions", pending_access), 404)


async def test_support_staff_reads_but_cannot_change(panel_app, http, clock, superuser_conn, gate_open) -> None:
    support = await make_staff(panel_app, http, clock, superuser_conn, role="support")
    assert (await call(http, "GET", "/institutions", support.access)).status_code == 200
    created = await call(http, "POST", "/institutions", support.access, {"name": "X", "slug": "x-support", "allowed_email_domains": []})
    assert_problem(created, 403)


async def test_admin_changes_need_a_recent_totp(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    clock.advance(timedelta(minutes=11))
    body = {"name": "Late", "slug": f"late-{uuid.uuid4().hex[:8]}", "allowed_email_domains": []}
    stale = await call(http, "POST", "/institutions", staff.access, body)
    assert_problem(stale, 403)
    assert stale.json()["code"] == "step_up_required"
    assert (await mfa_post(http, "/step-up", staff.access, {"code": code_now(staff.secret, clock)})).status_code == 204
    assert (await call(http, "POST", "/institutions", staff.access, body)).status_code == 201


# --- institutions --------------------------------------------------------------------------


async def test_institution_lifecycle_is_audited(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    slug = f"uni-{uuid.uuid4().hex[:12]}"
    created = await call(http, "POST", "/institutions", staff.access, {"name": "Yıldız", "slug": slug, "allowed_email_domains": ["YILDIZ.edu.tr", "yildiz.edu.tr."]})
    assert created.status_code == 201
    institution = created.json()
    assert institution["status"] == "pending"
    assert institution["allowed_email_domains"] == ["yildiz.edu.tr"]
    iid = institution["id"]

    assert_problem(await call(http, "POST", "/institutions", staff.access, {"name": "Dup", "slug": slug, "allowed_email_domains": []}), 409)
    # Pending: no invites yet.
    assert_problem(await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": "a@yildiz.edu.tr"}), 409)
    assert_problem(await call(http, "POST", f"/institutions/{iid}/suspend", staff.access), 409)
    assert (await call(http, "POST", f"/institutions/{iid}/activate", staff.access)).json()["status"] == "active"
    assert (await call(http, "POST", f"/institutions/{iid}/suspend", staff.access)).json()["status"] == "suspended"
    assert_problem(await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": "a@yildiz.edu.tr"}), 409)
    assert (await call(http, "POST", f"/institutions/{iid}/activate", staff.access)).json()["status"] == "active"
    changed = await call(http, "PUT", f"/institutions/{iid}/domains", staff.access, {"allowed_email_domains": ["std.yildiz.edu.tr"]})
    assert changed.json()["allowed_email_domains"] == ["std.yildiz.edu.tr"]
    assert_problem(await call(http, "PUT", f"/institutions/{iid}/domains", staff.access, {"allowed_email_domains": ["*.yildiz.edu.tr"]}), 400)

    assert await audit_actions(superuser_conn, iid) == [
        "institution.created",
        "institution.activated",
        "institution.suspended",
        "institution.activated",
        "institution.domains_changed",
    ]


async def test_platform_tenant_and_unknown_ids_are_404(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    assert_problem(await call(http, "POST", "/institutions/inst_platform/suspend", staff.access), 404)
    assert_problem(await call(http, "POST", "/institutions/inst_0000000000000000000000/suspend", staff.access), 404)
    listed = (await call(http, "GET", "/institutions?limit=100", staff.access)).json()["items"]
    assert all(item["slug"] != "platform" for item in listed)


async def test_institution_list_pages_with_signed_cursors(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    for _ in range(3):
        clock.advance(timedelta(seconds=1))
        await call(http, "POST", "/institutions", staff.access, {"name": "Page", "slug": f"p-{uuid.uuid4().hex[:10]}", "allowed_email_domains": []})
    seen: list[str] = []
    cursor = None
    while True:
        query = "?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = (await call(http, "GET", "/institutions" + query, staff.access)).json()
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) >= 3
    first = (await call(http, "GET", "/institutions?limit=1", staff.access)).json()["next_cursor"]
    tampered = first[:-2] + ("AA" if not first.endswith("AA") else "BB")
    assert_problem(await call(http, "GET", f"/institutions?cursor={tampered}", staff.access), 400)


# --- invites ----------------------------------------------------------------------------------


async def test_first_owner_invite_and_acceptance(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    email = f"Rektor@{d}"
    token = await invite_owner(http, panel_app, staff, iid, email)
    mail = panel_app.state.mailer.outbox[-1]
    assert mail.tag == "invite" and "Test Üniversitesi" in mail.text and "#" + token in mail.text

    preview = await http.post(f"{INVITES}/preview", json={"token": token}, headers=CSRF)
    assert preview.json() | {"expires_at": None} == {
        "institution_name": "Test Üniversitesi",
        "email": email,
        "role": "owner",
        "expires_at": None,
        "account_exists": False,
    }

    accepted = await accept(http, token)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json() == {"mfa": "enroll"}
    issued = set_cookies(accepted)
    assert {ACCESS_COOKIE, REFRESH_COOKIE} <= issued.keys()
    access = cookie_value(issued[ACCESS_COOKIE])
    # Straight to TOTP enrolment; the panel itself stays closed until then.
    assert (await mfa_post(http, "/totp/setup", access)).status_code == 200
    assert (await http.get("/admin/api/sessions", headers=cookies(access=access))).status_code == 403

    row = await superuser_conn.fetchrow(
        """SELECT u.email_verified_at, m.role FROM users u JOIN memberships m ON m.user_id = u.id
            JOIN institutions i ON i.id = m.institution_id WHERE u.email = $1 AND i.public_id = $2""",
        email,
        iid,
    )
    assert row["email_verified_at"] is not None and row["role"] == "owner"
    assert_problem(await accept(http, token), 404)  # single use
    # The institution has its owner: staff cannot seat another one.
    assert_problem(await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": f"other@{d}"}), 409)
    assert (await audit_actions(superuser_conn, iid))[-2:] == ["invite.created", "invite.accepted"]


async def test_unusable_invites_get_one_generic_answer(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    answers = []

    answers.append(await accept(http, "A" * 43))  # unknown
    answers.append(await accept(http, "not a token"))  # malformed
    expired = await invite_owner(http, panel_app, staff, iid, f"late@{d}")
    clock.advance(timedelta(hours=72, seconds=1))
    answers.append(await accept(http, expired))
    answers.append(await http.post(f"{INVITES}/preview", json={"token": expired}, headers=CSRF))
    clock.advance(timedelta(minutes=1))
    used = await invite_owner(http, panel_app, staff, iid, f"used@{d}") if await refreshed(http, staff, clock) else None
    assert (await accept(http, used)).status_code == 201
    answers.append(await accept(http, used))
    for response in answers:
        assert_problem(response, 404)
    assert len({(r.json()["code"], r.json()["title"]) for r in answers}) == 1


async def refreshed(http, staff: Staff, clock) -> bool:
    """Give an enrolled staff member a fresh, fully signed-in session after the clock moved."""
    login = await http.post("/admin/api/auth/login", json={"email": staff.email, "password": PASSWORD}, headers=CSRF)
    access = cookie_value(set_cookies(login)[ACCESS_COOKIE])
    verified = await mfa_post(http, "/totp/verify", access, {"code": code_now(staff.secret, clock)})
    assert verified.status_code == 204, verified.text
    staff.access = access
    return True


async def test_suspension_and_domain_changes_void_open_invites(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    token = await invite_owner(http, panel_app, staff, iid, f"a@{d}")
    await call(http, "POST", f"/institutions/{iid}/suspend", staff.access)
    suspended = await accept(http, token)
    assert_problem(suspended, 404)
    await call(http, "POST", f"/institutions/{iid}/activate", staff.access)
    await call(http, "PUT", f"/institutions/{iid}/domains", staff.access, {"allowed_email_domains": [domain()]})
    assert_problem(await accept(http, token), 404)
    assert_problem(await http.post(f"{INVITES}/preview", json={"token": token}, headers=CSRF), 404)


async def test_disallowed_domain_is_refused_at_invite(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    refused = (f"a@sub.{d}", "a@gmail.com", f"a@{d}.evil.com", "not-an-address", f"a b@{d}", f"a@{d}\r\nBcc: x@evil.com")
    for email in refused:
        assert_problem(await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": email}), 400)
    assert not [m for m in panel_app.state.mailer.outbox if m.to in refused]


async def test_a_new_invite_replaces_the_old_link(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    old = await invite_owner(http, panel_app, staff, iid, f"a@{d}")
    new = await invite_owner(http, panel_app, staff, iid, f"A@{d}")
    assert old != new
    assert_problem(await accept(http, old), 404)
    assert (await accept(http, new)).status_code == 201


async def test_concurrent_acceptances_use_the_invite_once(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    token = await invite_owner(http, panel_app, staff, iid, f"race@{d}")
    results = await asyncio.gather(accept(http, token), accept(http, token))
    assert sorted(r.status_code for r in results)[0] == 201
    assert sorted(r.status_code for r in results)[1] in (404, 409)
    count = await superuser_conn.fetchval("SELECT count(*) FROM users WHERE email = $1", f"race@{d}")
    assert count == 1


async def test_weak_password_names_the_rule_and_keeps_the_invite(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    token = await invite_owner(http, panel_app, staff, iid, f"pw@{d}")
    short = await accept(http, token, "kısa")
    assert_problem(short, 400)
    assert short.json()["code"] == "password_too_short"
    assert (await accept(http, token)).status_code == 201


async def test_existing_account_joins_only_from_its_own_session(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    first = await active_institution(http, staff, [d])
    second = await active_institution(http, staff, [d])
    email = f"multi@{d}"
    accepted = await accept(http, await invite_owner(http, panel_app, staff, first, email))
    assert accepted.status_code == 201
    token = await invite_owner(http, panel_app, staff, second, email)

    preview = await http.post(f"{INVITES}/preview", json={"token": token}, headers=CSRF)
    assert preview.json()["account_exists"] is True
    assert_problem(await accept(http, token), 409)  # sign in, then join
    # Somebody else's full session cannot take it.
    _, other_email = await make_account(panel_app)
    _, _, other_access = await enroll(http, other_email, clock)
    assert_problem(await http.post(f"{INVITES}/join", json={"token": token}, headers={**CSRF, **cookies(access=other_access)}), 404)
    # The invitee, fully signed in.
    access = cookie_value(set_cookies(accepted)[ACCESS_COOKIE])
    setup = await mfa_post(http, "/totp/setup", access)
    import base64

    secret = base64.b32decode(setup.json()["secret"] + "=" * (-len(setup.json()["secret"]) % 8))
    assert (await mfa_post(http, "/totp/confirm", access, {"code": code_now(secret, clock)})).status_code == 200
    joined = await http.post(f"{INVITES}/join", json={"token": token}, headers={**CSRF, **cookies(access=access)})
    assert joined.status_code == 204
    roles = await superuser_conn.fetchval(
        "SELECT count(*) FROM memberships m JOIN users u ON u.id = m.user_id WHERE u.email = $1", email
    )
    assert roles == 2
    assert (await audit_actions(superuser_conn, second))[-1] == "invite.accepted"


async def test_invite_endpoints_are_rate_limited(panel_app, http) -> None:
    statuses = [
        (await http.post(f"{INVITES}/preview", json={"token": "A" * 43}, headers=CSRF)).status_code for _ in range(11)
    ]
    assert statuses[:10] == [404] * 10
    assert statuses[10] == 429


async def test_mail_failure_is_503_and_a_retry_replaces_the_invite(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    mailer = panel_app.state.mailer
    mailer.injection.fail_with = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-mailer")
    try:
        failed = await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": f"m@{d}"})
    finally:
        mailer.injection.fail_with = None
    assert_problem(failed, 503)
    token = await invite_owner(http, panel_app, staff, iid, f"m@{d}")
    assert (await accept(http, token)).status_code == 201
    open_invites = await superuser_conn.fetchval("SELECT count(*) FROM invites WHERE email = $1", f"m@{d}")
    assert open_invites == 1


async def test_no_mailer_means_no_invite(panel_app, http, clock, superuser_conn, gate_open, monkeypatch) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    monkeypatch.setattr(panel_app.state.invites, "_mailer", None)
    assert_problem(await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": f"n@{d}"}), 503)
    assert await superuser_conn.fetchval("SELECT count(*) FROM invites WHERE email = $1", f"n@{d}") == 0


async def test_tokens_links_and_addresses_never_reach_the_logs(panel_app, http, clock, superuser_conn, gate_open, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    email = f"secret-owner@{d}"
    created = await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": email})
    token = last_token(panel_app, email)
    assert token not in created.text
    await http.post(f"{INVITES}/preview", json={"token": token}, headers=CSRF)
    await accept(http, token)
    logged = caplog.text
    assert token not in logged and "/invite#" not in logged and "secret-owner" not in logged
    stored = await superuser_conn.fetchval("SELECT token_hash FROM invites WHERE email = $1", email)
    assert token.encode() not in bytes(stored) and len(bytes(stored)) == 32


# --- registration and verification ------------------------------------------------------------------


async def test_there_is_no_public_registration(panel_app) -> None:
    # The schema lists every route (hidden routes fail the route-auth gate).
    paths = list(panel_app.openapi()["paths"])
    assert "/admin/api/invites/accept" in paths
    assert not [p for p in paths if re.search(r"regist|signup|sign-up|/users$", p)]
    # The only unauthenticated way to create an account is a valid invite token.
    public_creators = [p for p in paths if p.startswith("/admin/api/invites") and p.endswith("/accept")]
    assert public_creators == ["/admin/api/invites/accept"]


async def test_unverified_account_cannot_use_the_panel(panel_app, http) -> None:
    uid = await make_user(panel_app, verified=False)
    issued = await start(panel_app, uid)
    assert (await http.get("/admin/api/sessions", headers=cookies(access=issued.access_token))).status_code == 401
    _, email = await make_account(panel_app, verified=False)
    assert_problem(await http.post("/admin/api/auth/login", json={"email": email, "password": PASSWORD}, headers=CSRF), 401)


# --- database policies (defence in depth below the app checks) ----------------------------------


async def test_staff_policies_in_the_database(panel_app, superuser_conn, app_db) -> None:
    from sqlalchemy import text

    from app.db import user_session

    support = await make_user(panel_app)
    admin = await make_user(panel_app)
    outsider = await make_user(panel_app)
    await superuser_conn.execute("INSERT INTO platform_staff (user_id, role) VALUES ($1, 'support'), ($2, 'admin')", support, admin)
    async with user_session(app_db, outsider) as s:
        assert (await s.execute(text("SELECT count(*) FROM institutions"))).scalar_one() == 0
    async with user_session(app_db, support) as s:
        assert (await s.execute(text("SELECT count(*) FROM institutions"))).scalar_one() >= 1
        updated = await s.execute(text("UPDATE institutions SET name = name RETURNING id"))
        assert updated.all() == []
    async with user_session(app_db, admin) as s:
        platform = await s.execute(
            text("UPDATE institutions SET status = 'suspended' WHERE slug = 'platform' RETURNING id")
        )
        assert platform.all() == []
        # No staff policy on tenant content: memberships of other institutions stay invisible.
        assert (await s.execute(text("SELECT count(*) FROM memberships"))).scalar_one() == 0


# --- operator bootstrap (manage.py) ---------------------------------------------------------


async def test_operator_bootstraps_the_first_staff_member(panel_app, http, clock, superuser_conn, maint_db, gate_open) -> None:
    from app.services.identity import operator

    d = domain()
    assert await operator.set_platform_domains(maint_db, [d.upper()], clock()) == [d]
    with pytest.raises(operator.OperatorError):
        await operator.invite_by_slug(maint_db, "platform", "ops@gmail.com", "owner", clock())
    with pytest.raises(operator.OperatorError):
        await operator.invite_by_slug(maint_db, "no-such-slug", f"ops@{d}", "owner", clock())
    stored = await operator.invite_by_slug(maint_db, "platform", f"ops@{d}", "owner", clock())
    accepted = await accept(http, stored.token)
    assert accepted.status_code == 201

    with pytest.raises(operator.OperatorError):
        await operator.grant_staff(maint_db, f"ops@{d}", "root", clock())
    await operator.grant_staff(maint_db, f"ops@{d}", "admin", clock())
    access = cookie_value(set_cookies(accepted)[ACCESS_COOKIE])
    import base64

    setup = (await mfa_post(http, "/totp/setup", access)).json()["secret"]
    secret = base64.b32decode(setup + "=" * (-len(setup) % 8))
    assert (await mfa_post(http, "/totp/confirm", access, {"code": code_now(secret, clock)})).status_code == 200
    assert (await call(http, "GET", "/institutions", access)).status_code == 200

    assert await operator.revoke_staff(maint_db, f"ops@{d}") is True
    assert await operator.revoke_staff(maint_db, f"ops@{d}") is False
    assert_problem(await call(http, "GET", "/institutions", access), 404)
    actions = await audit_actions(superuser_conn, "inst_platform")
    assert actions[-5:] == ["institution.domains_changed", "invite.created", "invite.accepted", "staff.granted", "staff.revoked"]
    systems = await superuser_conn.fetch(
        "SELECT actor_type FROM audit_log WHERE action IN ('staff.granted', 'staff.revoked', 'invite.created') "
        "AND institution_id = '00000000-0000-7000-8000-000000000001' ORDER BY chain_index DESC LIMIT 3"
    )
    assert {r["actor_type"] for r in systems} == {"system"}


# --- review regressions -------------------------------------------------------------------------


async def test_staff_can_never_have_two_owner_invites_open(panel_app, http, clock, superuser_conn, gate_open) -> None:
    """Regression: two owner invites to different addresses both seated an owner."""
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    first = await invite_owner(http, panel_app, staff, iid, f"a@{d}")
    second = await invite_owner(http, panel_app, staff, iid, f"b@{d}")
    assert_problem(await accept(http, first), 404)
    assert (await accept(http, second)).status_code == 201
    assert_problem(await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": f"c@{d}"}), 409)
    owners = await superuser_conn.fetchval(
        "SELECT count(*) FROM memberships m JOIN institutions i ON i.id = m.institution_id WHERE i.public_id = $1 AND m.role = 'owner'",
        iid,
    )
    assert owners == 1


async def test_failed_resend_keeps_the_earlier_link_working(panel_app, http, clock, superuser_conn, gate_open) -> None:
    """Regression: a resend whose mail failed had already deleted the delivered invite."""
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    delivered = await invite_owner(http, panel_app, staff, iid, f"keep@{d}")
    mailer = panel_app.state.mailer
    mailer.injection.fail_with = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-mailer")
    try:
        resend = await call(http, "POST", f"/institutions/{iid}/owner-invites", staff.access, {"email": f"keep@{d}"})
    finally:
        mailer.injection.fail_with = None
    assert_problem(resend, 503)
    assert (await accept(http, delivered)).status_code == 201


async def test_staff_policies_do_not_widen_a_tenant_session(panel_app, superuser_conn, app_db) -> None:
    """Regression: inside a tenant session, a staff member saw and could update every institution."""
    from sqlalchemy import text

    from app.db import tenant_session
    from app.ids import PLATFORM_INSTITUTION_ID

    admin = await make_user(panel_app)
    await superuser_conn.execute("INSERT INTO platform_staff (user_id, role) VALUES ($1, 'admin')", admin)
    other = uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO institutions (id, public_id, name, slug, status) VALUES ($1, $2, 'Other', $3, 'active')",
        other,
        "inst_" + uuid.uuid4().hex[:22],
        f"other-{other.hex[:12]}",
    )
    async with tenant_session(app_db, PLATFORM_INSTITUTION_ID, user_id=admin) as s:
        assert (await s.execute(text("SELECT count(*) FROM institutions"))).scalar_one() == 1
        touched = await s.execute(text("UPDATE institutions SET name = name WHERE slug <> 'platform' RETURNING id"))
        assert touched.all() == []


async def test_acceptance_rechecks_the_institution_in_its_transaction(panel_app, http, clock, superuser_conn, gate_open, monkeypatch) -> None:
    """Regression: a suspension between the token check and the claim still created the account."""
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    d = domain()
    iid = await active_institution(http, staff, [d])
    token = await invite_owner(http, panel_app, staff, iid, f"slow@{d}")
    passwords = panel_app.state.passwords
    real_hash = passwords.hash

    async def hash_then_suspend(password: str) -> str:
        hashed = await real_hash(password)
        await superuser_conn.execute("UPDATE institutions SET status = 'suspended' WHERE public_id = $1", iid)
        return hashed

    monkeypatch.setattr(passwords, "hash", hash_then_suspend)
    assert_problem(await accept(http, token), 404)
    assert await superuser_conn.fetchval("SELECT count(*) FROM users WHERE email = $1", f"slow@{d}") == 0


async def test_operator_finds_accounts_by_normalized_address(panel_app, http, clock, maint_db, gate_open) -> None:
    from app.services.identity import operator

    d = domain()
    await operator.set_platform_domains(maint_db, [d], clock())
    stored = await operator.invite_by_slug(maint_db, "platform", f"norm@{d}", "owner", clock())
    assert (await accept(http, stored.token)).status_code == 201
    await operator.grant_staff(maint_db, f"  norm@{d.upper()} ", "support", clock())
    assert await operator.revoke_staff(maint_db, f"norm@{d.upper()}") is True
    with pytest.raises(operator.OperatorError):
        await operator.grant_staff(maint_db, "not an address", "support", clock())


def test_operator_links_need_the_https_panel_outside_local() -> None:
    from app.config import DatabaseAdminSettings, Environment, WeakSecretError

    with pytest.raises(WeakSecretError):
        DatabaseAdminSettings(justbot_env=Environment.PROD, public_panel_origin="http://localhost:8082").panel_origin_for_links()
    with pytest.raises(ValueError):
        DatabaseAdminSettings(justbot_env=Environment.LOCAL, public_panel_origin="https://panel.example/")
    prod = DatabaseAdminSettings(justbot_env=Environment.PROD, public_panel_origin="https://panel.example")
    assert prod.panel_origin_for_links() == "https://panel.example"
    # The migration job builds the same settings without any origin: that must keep working.
    assert DatabaseAdminSettings(justbot_env=Environment.PROD).public_panel_origin
