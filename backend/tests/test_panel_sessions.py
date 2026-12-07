# covers: SEC-001, SEC-046, SEC-047, SEC-048
"""Panel sessions end to end: real tokens, real Postgres, frozen clock (no session mocks)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.db import user_session
from app.ids import public_id, uuid7
from app.models import User, UserSession
from app.security.keys import IP_HASH_PURPOSE, derive_key
from app.security.panel_auth import ACCESS_COOKIE, CSRF_HEADER, REFRESH_COOKIE
from app.services.auth.sessions import ABSOLUTE_TTL, IDLE_TTL, IssuedSession

pytestmark = [pytest.mark.db, pytest.mark.redis]

PANEL_ORIGIN = "http://localhost:8082"
CSRF = {CSRF_HEADER: "1", "origin": PANEL_ORIGIN}


@dataclass
class FrozenClock:
    now: datetime = field(default_factory=lambda: datetime(2026, 12, 7, 9, 0, tzinfo=UTC))

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock()


async def clear_limits(redis_client) -> None:
    """Tests share one frozen start time, so earlier tests' limiter entries would count."""
    for pattern in ("rl:*", "login:*", "mfa:*"):
        async for key in redis_client.scan_iter(match=pattern):
            await redis_client.delete(key)


@pytest.fixture
async def panel_app(pg, redis_client, redis_settings, clock):
    from app.config import Environment, Settings
    from app.main import create_app

    await clear_limits(redis_client)
    settings = redis_settings.model_copy(
        update={
            "justbot_env": Environment.TEST,
            "postgres_host": pg.superuser["host"],
            "postgres_port": pg.superuser["port"],
            "postgres_db": pg.name,
            "postgres_app_password": SecretStr(pg.passwords.app),
            "public_panel_origin": PANEL_ORIGIN,
        }
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        app.state.clock = clock
        yield app


@pytest.fixture
async def http(panel_app) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=panel_app, raise_app_exceptions=False, client=("198.51.100.20", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="https://panel.test") as c:
        yield c


async def make_user(app, status: str = "active", *, verified: bool = True) -> uuid.UUID:
    uid = uuid7()
    async with user_session(app.state.db, uid) as s:
        s.add(
            User(
                id=uid,
                public_id=public_id("usr"),
                email=f"admin-{uid.hex[-12:]}@example.edu.tr",
                password_hash="$argon2id$placeholder",
                status=status,
                email_verified_at=datetime(2026, 12, 1, tzinfo=UTC) if verified else None,
            )
        )
    return uid


async def start(app, uid: uuid.UUID, *, mfa: bool = True, ip: str = "203.0.113.5") -> IssuedSession:
    return await app.state.sessions.start(uid, ip=ip, user_agent="pytest-agent/1.0", mfa_verified=mfa)


def cookies(*, access: str | None = None, refresh: str | None = None) -> dict[str, str]:
    parts = []
    if access is not None:
        parts.append(f"{ACCESS_COOKIE}={access}")
    if refresh is not None:
        parts.append(f"{REFRESH_COOKIE}={refresh}")
    return {"cookie": "; ".join(parts)} if parts else {}


def set_cookies(response: httpx.Response) -> dict[str, str]:
    """Cookie name -> full Set-Cookie line."""
    return {line.split("=", 1)[0]: line for line in response.headers.get_list("set-cookie")}


def cookie_value(line: str) -> str:
    return line.split(";", 1)[0].split("=", 1)[1]


async def do_refresh(http: httpx.AsyncClient, refresh: str) -> httpx.Response:
    return await http.post("/admin/api/auth/refresh", headers={**CSRF, **cookies(refresh=refresh)})


async def list_sessions(http: httpx.AsyncClient, access: str) -> httpx.Response:
    return await http.get("/admin/api/sessions", headers=cookies(access=access))


async def family_rows(app, uid: uuid.UUID) -> list[UserSession]:
    async with user_session(app.state.db, uid) as s:
        return list((await s.scalars(select(UserSession).where(UserSession.user_id == uid))).all())


def assert_problem(response: httpx.Response, status: int) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")


# --- rotation and reuse -----------------------------------------------------


async def test_session_rotation_reuse(panel_app, http) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    assert (await list_sessions(http, first.access_token)).status_code == 200

    rotated = await do_refresh(http, first.refresh_token)
    assert rotated.status_code == 204, rotated.text
    issued = set_cookies(rotated)
    second_access = cookie_value(issued[ACCESS_COOKIE])
    second_refresh = cookie_value(issued[REFRESH_COOKIE])
    assert second_refresh != first.refresh_token
    assert (await list_sessions(http, second_access)).status_code == 200

    # The rotated token comes back: theft is assumed and the whole family dies.
    replay = await do_refresh(http, first.refresh_token)
    assert_problem(replay, 401)
    cleared = set_cookies(replay)
    assert "Max-Age=0" in cleared[ACCESS_COOKIE] and "Max-Age=0" in cleared[REFRESH_COOKIE]

    assert_problem(await list_sessions(http, second_access), 401)
    assert_problem(await list_sessions(http, first.access_token), 401)
    assert_problem(await do_refresh(http, second_refresh), 401)

    rows = await family_rows(panel_app, uid)
    assert len(rows) == 2
    assert {r.revoked_reason for r in rows} == {"reuse_detected"}


async def test_concurrent_refresh_with_one_token_revokes_the_family(panel_app, http) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    results = await asyncio.gather(*(do_refresh(http, first.refresh_token) for _ in range(2)))
    assert sum(r.status_code == 204 for r in results) <= 1
    for r in results:
        if r.status_code == 204:
            assert_problem(await list_sessions(http, cookie_value(set_cookies(r)[ACCESS_COOKIE])), 401)
    assert all(r.revoked_reason == "reuse_detected" for r in await family_rows(panel_app, uid))


async def test_cookies_are_host_prefixed_strict_and_http_only(panel_app, http) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    response = await do_refresh(http, first.refresh_token)
    lines = set_cookies(response)
    assert set(lines) == {ACCESS_COOKIE, REFRESH_COOKIE}
    for name, line in lines.items():
        assert name.startswith("__Host-")
        attrs = {a.strip().lower() for a in line.split(";")[1:]}
        assert {"httponly", "secure", "samesite=strict", "path=/"} <= attrs
        assert not any(a.startswith("domain") for a in attrs)
    assert "max-age=900" in lines[ACCESS_COOKIE].lower()
    assert response.headers["cache-control"] == "no-store"


# --- lifetimes with a frozen clock --------------------------------------------


async def test_access_token_expires_after_15_minutes_but_refresh_still_works(panel_app, http, clock) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    clock.advance(timedelta(minutes=15))
    assert_problem(await list_sessions(http, first.access_token), 401)
    refreshed = await do_refresh(http, first.refresh_token)
    assert refreshed.status_code == 204
    assert (await list_sessions(http, cookie_value(set_cookies(refreshed)[ACCESS_COOKIE]))).status_code == 200


async def test_idle_session_is_rejected(panel_app, http, clock) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    clock.advance(IDLE_TTL)
    assert_problem(await do_refresh(http, first.refresh_token), 401)


async def test_activity_keeps_the_session_out_of_idle(panel_app, http, clock) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    clock.advance(timedelta(minutes=10))
    assert (await list_sessions(http, first.access_token)).status_code == 200
    clock.advance(IDLE_TTL - timedelta(minutes=1))
    assert (await do_refresh(http, first.refresh_token)).status_code == 204


async def test_absolute_lifetime_ends_the_family_despite_activity(panel_app, http, clock) -> None:
    uid = await make_user(panel_app)
    refresh = (await start(panel_app, uid)).refresh_token
    elapsed = timedelta(0)
    step = timedelta(hours=11)
    while elapsed + step < ABSOLUTE_TTL:
        clock.advance(step)
        elapsed += step
        response = await do_refresh(http, refresh)
        assert response.status_code == 204, elapsed
        lines = set_cookies(response)
        refresh = cookie_value(lines[REFRESH_COOKIE])
        remaining = int((ABSOLUTE_TTL - elapsed).total_seconds())
        assert f"Max-Age={remaining}" in lines[REFRESH_COOKIE]
    clock.advance(ABSOLUTE_TTL - elapsed)
    assert_problem(await do_refresh(http, refresh), 401)


async def test_access_token_never_outlives_the_family(panel_app, http, clock) -> None:
    uid = await make_user(panel_app)
    refresh = (await start(panel_app, uid)).refresh_token
    for _ in range(30):  # 330 h of activity, each refresh inside the idle window
        clock.advance(timedelta(hours=11))
        refresh = cookie_value(set_cookies(await do_refresh(http, refresh))[REFRESH_COOKIE])
    clock.advance(ABSOLUTE_TTL - timedelta(hours=330, minutes=5))
    last = await do_refresh(http, refresh)
    assert last.status_code == 204
    assert "Max-Age=300" in set_cookies(last)[ACCESS_COOKIE]


# --- revocation and logout ----------------------------------------------------


async def test_logout_revokes_the_family_and_clears_cookies(panel_app, http) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    response = await http.post("/admin/api/auth/logout", headers={**CSRF, **cookies(access=first.access_token)})
    assert response.status_code == 204
    assert "Max-Age=0" in set_cookies(response)[ACCESS_COOKIE]
    assert_problem(await list_sessions(http, first.access_token), 401)
    assert_problem(await do_refresh(http, first.refresh_token), 401)
    assert {r.revoked_reason for r in await family_rows(panel_app, uid)} == {"logout"}


async def test_session_list_shows_devices_and_revokes_one(panel_app, http, clock) -> None:
    uid = await make_user(panel_app)
    laptop = await start(panel_app, uid)
    clock.advance(timedelta(minutes=5))
    phone = await start(panel_app, uid)

    listed = await list_sessions(http, laptop.access_token)
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert {i["id"] for i in items} == {laptop.family_public_id, phone.family_public_id}
    assert [i["current"] for i in items if i["id"] == laptop.family_public_id] == [True]
    assert all(i["user_agent"] == "pytest-agent/1.0" for i in items)
    assert set(items[0]) == {"id", "started_at", "last_used_at", "expires_at", "user_agent", "current"}

    revoked = await http.post(
        f"/admin/api/sessions/{phone.family_public_id}/revoke", headers={**CSRF, **cookies(access=laptop.access_token)}
    )
    assert revoked.status_code == 204
    assert "set-cookie" not in revoked.headers
    assert_problem(await list_sessions(http, phone.access_token), 401)
    assert (await list_sessions(http, laptop.access_token)).status_code == 200

    again = await http.post(
        f"/admin/api/sessions/{phone.family_public_id}/revoke", headers={**CSRF, **cookies(access=laptop.access_token)}
    )
    assert_problem(again, 404)


async def test_cannot_revoke_or_see_another_users_session(panel_app, http) -> None:
    me = await start(panel_app, await make_user(panel_app))
    other_uid = await make_user(panel_app)
    other = await start(panel_app, other_uid)

    listed = (await list_sessions(http, me.access_token)).json()["items"]
    assert other.family_public_id not in {i["id"] for i in listed}
    response = await http.post(
        f"/admin/api/sessions/{other.family_public_id}/revoke", headers={**CSRF, **cookies(access=me.access_token)}
    )
    assert_problem(response, 404)
    assert (await list_sessions(http, other.access_token)).status_code == 200
    for bogus in ("ses_short", "usr_" + "A" * 22, "not-an-id"):
        response = await http.post(f"/admin/api/sessions/{bogus}/revoke", headers={**CSRF, **cookies(access=me.access_token)})
        assert_problem(response, 404)


async def test_logout_everywhere(panel_app, http) -> None:
    uid = await make_user(panel_app)
    current, other_a, other_b = [await start(panel_app, uid) for _ in range(3)]

    kept = await http.post(
        "/admin/api/sessions/revoke-all", json={"keep_current": True}, headers={**CSRF, **cookies(access=current.access_token)}
    )
    assert kept.status_code == 204
    assert "set-cookie" not in kept.headers
    for gone in (other_a, other_b):
        assert_problem(await list_sessions(http, gone.access_token), 401)
    assert (await list_sessions(http, current.access_token)).status_code == 200

    everything = await http.post("/admin/api/sessions/revoke-all", headers={**CSRF, **cookies(access=current.access_token)})
    assert everything.status_code == 204
    assert "Max-Age=0" in set_cookies(everything)[REFRESH_COOKIE]
    assert_problem(await list_sessions(http, current.access_token), 401)
    assert {r.revoked_reason for r in await family_rows(panel_app, uid)} == {"logout_all"}


async def test_disabled_user_loses_access_and_refresh(panel_app, http, superuser_conn) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    await superuser_conn.execute("UPDATE users SET status = 'disabled' WHERE id = $1", uid)
    assert_problem(await list_sessions(http, first.access_token), 401)
    assert_problem(await do_refresh(http, first.refresh_token), 401)
    # Regression: the refused refresh writes nothing (it used to stamp revoked_reason='admin').
    rows = await family_rows(panel_app, uid)
    assert len(rows) == 1 and rows[0].rotated_at is None and rows[0].revoked_reason is None


async def test_logout_after_access_token_expired_uses_the_refresh_cookie(panel_app, http, clock) -> None:
    """Regression: logout used to 401 on a stale access token and leave the family live."""
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    clock.advance(timedelta(minutes=20))
    response = await http.post(
        "/admin/api/auth/logout", headers={**CSRF, **cookies(access=first.access_token, refresh=first.refresh_token)}
    )
    assert response.status_code == 204
    assert "Max-Age=0" in set_cookies(response)[REFRESH_COOKIE]
    assert_problem(await do_refresh(http, first.refresh_token), 401)
    assert {r.revoked_reason for r in await family_rows(panel_app, uid)} == {"logout"}


async def test_logout_with_a_rotated_refresh_token_is_reuse(panel_app, http) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    await do_refresh(http, first.refresh_token)
    response = await http.post("/admin/api/auth/logout", headers={**CSRF, **cookies(refresh=first.refresh_token)})
    assert response.status_code == 204
    assert {r.revoked_reason for r in await family_rows(panel_app, uid)} == {"reuse_detected"}


async def test_logout_with_unknown_cookies_still_clears_them(panel_app, http) -> None:
    response = await http.post(
        "/admin/api/auth/logout", headers={**CSRF, **cookies(access="garbage", refresh="A" * 43)}
    )
    assert response.status_code == 204
    assert "Max-Age=0" in set_cookies(response)[ACCESS_COOKIE]
    assert_problem(await http.post("/admin/api/auth/logout", headers=CSRF), 401)


async def _race_refresh(panel_app, http, monkeypatch, column: str) -> uuid.UUID:
    """Refresh while another request rotates or revokes the same row between lookup and update."""
    from sqlalchemy import update

    import app.services.auth.sessions as sessions_module

    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    real_user_active = sessions_module._user_active

    async def interleaved(s, user_id):
        values = {"rotated_at": panel_app.state.clock()} if column == "rotated_at" else {
            "revoked_at": panel_app.state.clock(),
            "revoked_reason": "logout",
        }
        await s.execute(update(UserSession).where(UserSession.user_id == user_id).values(**values))
        return await real_user_active(s, user_id)

    monkeypatch.setattr(sessions_module, "_user_active", interleaved)
    assert_problem(await do_refresh(http, first.refresh_token), 401)
    return uid


async def test_refresh_losing_to_a_concurrent_logout_is_not_reuse(panel_app, http, monkeypatch, caplog) -> None:
    """Regression: a lost race against logout was logged and recorded as token theft."""
    uid = await _race_refresh(panel_app, http, monkeypatch, "revoked_at")
    assert {r.revoked_reason for r in await family_rows(panel_app, uid)} == {"logout"}
    assert "session_refresh_reuse_detected" not in caplog.text


async def test_refresh_losing_to_a_concurrent_rotation_is_reuse(panel_app, http, monkeypatch, caplog) -> None:
    uid = await _race_refresh(panel_app, http, monkeypatch, "rotated_at")
    assert {r.revoked_reason for r in await family_rows(panel_app, uid)} == {"reuse_detected"}
    # Also proves caplog sees this logger, so the negative check in the logout race is not vacuous.
    assert "session_refresh_reuse_detected" in caplog.text


async def test_revoking_a_session_that_is_no_longer_live_is_404(panel_app, http, clock) -> None:
    """Regression: an idle-expired family was 'revoked' (204) though the list does not show it."""
    uid = await make_user(panel_app)
    stale = await start(panel_app, uid)
    clock.advance(IDLE_TTL + timedelta(minutes=1))
    fresh = await start(panel_app, uid)
    response = await http.post(
        f"/admin/api/sessions/{stale.family_public_id}/revoke", headers={**CSRF, **cookies(access=fresh.access_token)}
    )
    assert_problem(response, 404)
    stale_rows = [r for r in await family_rows(panel_app, uid) if r.family_public_id == stale.family_public_id]
    assert [r.revoked_at for r in stale_rows] == [None]


# --- MFA gate, tampering, CSRF ------------------------------------------------


async def test_session_without_mfa_is_limited_to_logout(panel_app, http) -> None:
    uid = await make_user(panel_app)
    pending = await start(panel_app, uid, mfa=False)
    assert_problem(await list_sessions(http, pending.access_token), 403)
    revoke_all = await http.post("/admin/api/sessions/revoke-all", headers={**CSRF, **cookies(access=pending.access_token)})
    assert_problem(revoke_all, 403)
    # MFA state survives rotation: refreshing does not upgrade the session.
    refreshed = await do_refresh(http, pending.refresh_token)
    assert_problem(await list_sessions(http, cookie_value(set_cookies(refreshed)[ACCESS_COOKIE])), 403)
    logout = await http.post(
        "/admin/api/auth/logout", headers={**CSRF, **cookies(access=cookie_value(set_cookies(refreshed)[ACCESS_COOKIE]))}
    )
    assert logout.status_code == 204


async def test_tampered_or_foreign_access_tokens_are_rejected(panel_app, http) -> None:
    from app.security.keys import ACCESS_TOKEN_PURPOSE
    from app.services.auth.tokens import AccessClaims, AccessTokenCodec

    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    flipped = first.access_token[:-2] + ("A" if first.access_token[-2] != "A" else "B") + first.access_token[-1]
    assert_problem(await list_sessions(http, flipped), 401)
    # A correctly signed token for a family that does not exist names nothing.
    codec = AccessTokenCodec(
        derive_key(panel_app.state.settings.session_secret.get_secret_value(), ACCESS_TOKEN_PURPOSE)
    )
    now = panel_app.state.clock()
    forged = codec.encode(AccessClaims(uid, uuid7(), now, now + timedelta(minutes=5)))
    assert_problem(await list_sessions(http, forged), 401)
    assert_problem(await http.get("/admin/api/sessions"), 401)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"origin": PANEL_ORIGIN},
        {CSRF_HEADER: "1"},
        {CSRF_HEADER: "1", "origin": "https://evil.example"},
        {CSRF_HEADER: "1", "origin": PANEL_ORIGIN + ".evil.example"},
        {CSRF_HEADER: "true", "origin": PANEL_ORIGIN},
        {CSRF_HEADER: "1", "origin": "null"},
    ],
)
async def test_state_changing_request_without_csrf_proof_is_forbidden(panel_app, http, headers) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid)
    for path, cookie in (
        ("/admin/api/auth/refresh", cookies(refresh=first.refresh_token)),
        ("/admin/api/auth/logout", cookies(access=first.access_token)),
        ("/admin/api/sessions/revoke-all", cookies(access=first.access_token)),
    ):
        assert_problem(await http.post(path, headers={**headers, **cookie}), 403)
    # Nothing was rotated or revoked by the refused requests.
    rows = await family_rows(panel_app, uid)
    assert len(rows) == 1 and rows[0].rotated_at is None and rows[0].revoked_at is None


async def test_ip_is_stored_only_as_keyed_hash(panel_app, http) -> None:
    uid = await make_user(panel_app)
    first = await start(panel_app, uid, ip="203.0.113.5")
    await do_refresh(http, first.refresh_token)
    key = derive_key(panel_app.state.settings.session_secret.get_secret_value(), IP_HASH_PURPOSE)
    # The frozen clock gives both rows one timestamp: order by rotation (the rotated row came first).
    rows = sorted(await family_rows(panel_app, uid), key=lambda r: r.rotated_at is None)
    expected = [hmac.new(key, ip.encode(), hashlib.sha256).hexdigest() for ip in ("203.0.113.5", "198.51.100.20")]
    assert [r.ip_hash for r in rows] == expected
    for row in rows:
        assert "203.0.113" not in (row.ip_hash or "") and "198.51" not in (row.ip_hash or "")
