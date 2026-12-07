# covers: SEC-043, SEC-044, SEC-046, SEC-062, SEC-065, API-003, API-004
"""Panel login end to end: real Argon2, real Postgres and Redis, frozen clock."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.db import user_session
from app.ids import public_id, uuid7
from app.models import User, UserSession
from app.security.panel_auth import ACCESS_COOKIE, REFRESH_COOKIE
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookie_value,
    cookies,
    http,
    panel_app,
    set_cookies,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]

PASSWORD = "plum orchard lantern 42"
LOGIN = "/admin/api/auth/login"


async def make_account(
    app, *, password: str = PASSWORD, verified: bool = True, status: str = "active", hash_override: str | None = None
) -> tuple[uuid.UUID, str]:
    uid = uuid7()
    email = f"owner-{uid.hex[-12:]}@example.edu.tr"
    password_hash = hash_override or await app.state.passwords.hash(password)
    async with user_session(app.state.db, uid) as s:
        s.add(
            User(
                id=uid,
                public_id=public_id("usr"),
                email=email,
                password_hash=password_hash,
                status=status,
                email_verified_at=datetime(2026, 12, 1, tzinfo=UTC) if verified else None,
            )
        )
    return uid, email


async def login(http: httpx.AsyncClient, email: str, password: str = PASSWORD) -> httpx.Response:
    return await http.post(LOGIN, json={"email": email, "password": password}, headers=CSRF)


def comparable(response: httpx.Response) -> tuple[int, dict]:
    body = response.json()
    body.pop("request_id", None)
    return response.status_code, body


async def test_login_opens_a_session_that_still_needs_mfa(panel_app, http) -> None:
    uid, email = await make_account(panel_app)
    response = await login(http, email)
    assert response.status_code == 200, response.text
    assert response.json() == {"mfa": "enroll"}
    assert response.headers["RateLimit-Limit"] == "10"
    assert response.headers["RateLimit-Remaining"] == "9"
    assert response.headers["cache-control"] == "no-store"
    issued = set_cookies(response)
    assert set(issued) == {ACCESS_COOKIE, REFRESH_COOKIE}
    access = cookie_value(issued[ACCESS_COOKIE])
    # Signed in, but the MFA step is still open: panel routes refuse, logout works.
    assert_problem(await http.get("/admin/api/sessions", headers=cookies(access=access)), 403)
    async with user_session(panel_app.state.db, uid) as s:
        rows = (await s.scalars(select(UserSession).where(UserSession.user_id == uid))).all()
    assert len(rows) == 1 and rows[0].mfa_verified_at is None


async def test_login_reports_verify_when_totp_is_enrolled(panel_app, http, superuser_conn) -> None:
    uid, email = await make_account(panel_app)
    await superuser_conn.execute(
        "UPDATE users SET totp_secret_enc = '\\x00'::bytea, totp_enabled_at = now() WHERE id = $1", uid
    )
    response = await login(http, email)
    assert response.json() == {"mfa": "verify"}


async def test_login_email_is_case_insensitive(panel_app, http) -> None:
    _, email = await make_account(panel_app)
    assert (await login(http, email.upper())).status_code == 200


async def test_unknown_email_and_wrong_password_look_the_same(panel_app, http) -> None:
    _, email = await make_account(panel_app)
    wrong_password = await login(http, email, "not the right password 1")
    unknown_email = await login(http, "nobody-here@example.edu.tr", "not the right password 1")
    assert comparable(wrong_password) == comparable(unknown_email)
    assert wrong_password.status_code == 401
    assert wrong_password.json()["code"] == "invalid_credentials"
    assert wrong_password.json()["title"] == "E-posta veya parola hatalı."
    assert "set-cookie" not in wrong_password.headers and "set-cookie" not in unknown_email.headers
    for name in ("RateLimit-Limit", "RateLimit-Reset"):
        assert wrong_password.headers[name] == unknown_email.headers[name]


async def test_unknown_email_runs_a_dummy_argon2_verify(panel_app, http, monkeypatch) -> None:
    """Timing parity: unknown accounts pay the same Argon2 cost as known ones."""
    calls: list[str] = []
    service = panel_app.state.passwords
    real_dummy, real_verify = service.dummy_verify, service.verify

    inside_dummy = False

    async def dummy(password):
        nonlocal inside_dummy
        calls.append("dummy")
        inside_dummy = True
        try:
            return await real_dummy(password)
        finally:
            inside_dummy = False

    async def verify(stored, password):
        if not inside_dummy:  # dummy_verify runs the real verify itself
            calls.append("verify")
        return await real_verify(stored, password)

    monkeypatch.setattr(service, "dummy_verify", dummy)
    monkeypatch.setattr(service, "verify", verify)
    _, email = await make_account(panel_app)
    await login(http, "ghost@example.edu.tr", "whatever password 1")
    await login(http, email, "whatever password 1")
    assert calls == ["dummy", "verify"]


async def test_eleventh_attempt_from_one_ip_gets_429(panel_app, http, clock) -> None:
    responses = [await login(http, f"user{i}@example.edu.tr", "some password here") for i in range(11)]
    assert [r.status_code for r in responses] == [401] * 10 + [429]
    refused = responses[-1]
    assert_problem(refused, 429)
    assert refused.json()["code"] == "rate_limited"
    assert int(refused.headers["Retry-After"]) >= 1
    assert refused.headers["RateLimit-Remaining"] == "0"
    # The right password does not bypass the IP limit either.
    _, email = await make_account(panel_app)
    assert (await login(http, email)).status_code == 429
    clock.advance(timedelta(minutes=1))
    assert (await login(http, email)).status_code == 200


async def test_lock_rejects_the_right_password_and_escalates(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    for expected_seconds in (60, 300):
        for _ in range(5):
            assert (await login(http, email, "wrong password guess")).status_code == 401
        locked = await login(http, email)  # correct password
        assert_problem(locked, 429)
        assert locked.headers["Retry-After"] == str(expected_seconds)
        assert "set-cookie" not in locked.headers
        clock.advance(timedelta(seconds=expected_seconds))
    # Lock over: the right password works and clears the state.
    assert (await login(http, email)).status_code == 200
    clock.advance(timedelta(minutes=1))
    for _ in range(5):
        await login(http, email, "wrong password guess")
    assert (await login(http, email)).headers["Retry-After"] == "60"


async def test_unknown_email_locks_exactly_like_a_real_one(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    ghost = "ghost-account@example.edu.tr"
    # A second peer address, so the two accounts do not share one IP budget.
    transport = httpx.ASGITransport(app=panel_app, raise_app_exceptions=False, client=("198.51.100.21", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="https://panel.test") as other_ip:
        for _ in range(5):
            await login(http, email, "wrong password guess")
            await login(other_ip, ghost, "wrong password guess")
        clock.advance(timedelta(seconds=1))
        real = await login(http, email, "wrong password guess")
        fake = await login(other_ip, ghost, "wrong password guess")
    assert comparable(real) == comparable(fake)
    assert real.status_code == 429
    assert real.headers["Retry-After"] == fake.headers["Retry-After"]


async def test_disabled_or_unverified_account_cannot_log_in(panel_app, http) -> None:
    _, disabled = await make_account(panel_app, status="disabled")
    _, unverified = await make_account(panel_app, verified=False)
    _, active = await make_account(panel_app)
    expected = comparable(await login(http, active, "wrong password guess"))
    for email in (disabled, unverified):
        response = await login(http, email)
        assert comparable(response) == expected
        assert "set-cookie" not in response.headers


async def test_login_upgrades_an_outdated_hash(panel_app, http, superuser_conn) -> None:
    from argon2 import PasswordHasher

    old = PasswordHasher(time_cost=2, memory_cost=19_456, parallelism=1).hash(PASSWORD)
    uid, email = await make_account(panel_app, hash_override=old)
    assert (await login(http, email)).status_code == 200
    # The app role cannot read password hashes at all; inspect as superuser.
    stored = await superuser_conn.fetchval("SELECT password_hash FROM users WHERE id = $1", uid)
    assert stored is not None and stored != old
    assert not panel_app.state.passwords.needs_rehash(stored)
    assert (await login(http, email)).status_code == 200


async def test_login_requires_csrf_proof(panel_app, http) -> None:
    _, email = await make_account(panel_app)
    for headers in ({}, {"x-justbot-csrf": "1"}, {"origin": CSRF["origin"]}):
        response = await http.post(LOGIN, json={"email": email, "password": PASSWORD}, headers=headers)
        assert_problem(response, 403)


async def test_refresh_is_rate_limited_per_ip(panel_app, http) -> None:
    statuses = [
        (await http.post("/admin/api/auth/refresh", headers={**CSRF, **cookies(refresh="A" * 43)})).status_code
        for _ in range(31)
    ]
    assert statuses == [401] * 30 + [429]


@pytest.fixture
async def app_without_redis(pg, redis_settings, clock):
    from pydantic import SecretStr

    from app.main import create_app

    settings = redis_settings.model_copy(
        update={
            "redis_port": 1,
            "postgres_host": pg.superuser["host"],
            "postgres_port": pg.superuser["port"],
            "postgres_db": pg.name,
            "postgres_app_password": SecretStr(pg.passwords.app),
        }
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        app.state.clock = clock
        yield app


async def test_login_fails_closed_without_redis(app_without_redis) -> None:
    _, email = await make_account(app_without_redis)
    transport = httpx.ASGITransport(app=app_without_redis, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="https://panel.test") as client:
        origin = app_without_redis.state.settings.public_panel_origin
        response = await client.post(
            LOGIN, json={"email": email, "password": PASSWORD}, headers={"x-justbot-csrf": "1", "origin": origin}
        )
    assert_problem(response, 503)
    assert response.json()["code"] == "service_degraded"
    assert "set-cookie" not in response.headers


async def test_parallel_guesses_cannot_outrun_the_lock(panel_app, http, monkeypatch) -> None:
    """Regression: 50 parallel guesses all passed the lock check before any failure was counted."""
    _, email = await make_account(panel_app)
    checked: list[int] = []
    service = panel_app.state.passwords
    real_verify = service.verify

    async def counting_verify(stored, password):
        checked.append(1)
        return await real_verify(stored, password)

    monkeypatch.setattr(service, "verify", counting_verify)
    clients = []
    for i in range(5):
        transport = httpx.ASGITransport(app=panel_app, raise_app_exceptions=False, client=(f"198.51.100.{40 + i}", 50000))
        clients.append(httpx.AsyncClient(transport=transport, base_url="https://panel.test"))
    try:
        burst = [login(c, email, f"guess number {n:02d}") for c in clients for n in range(10)]
        responses = await asyncio.gather(*burst)
    finally:
        for c in clients:
            await c.aclose()
    assert len(checked) <= 5
    assert sum(r.status_code == 401 for r in responses) <= 5
    assert sum(r.status_code == 429 for r in responses) >= 45
    # And the right password is refused while the lock holds.
    assert (await login(http, email)).status_code == 429


@pytest.mark.parametrize("email", ["a" + chr(0) + "b@example.edu.tr", chr(0) * 3 + "@x"])
async def test_email_with_nul_is_a_generic_401(panel_app, http, email) -> None:
    """Regression: NUL reached asyncpg and turned into a 500."""
    response = await login(http, email, "some password here")
    unknown = await login(http, "nobody-at-all@example.edu.tr", "some password here")
    assert comparable(response) == comparable(unknown)


async def test_email_with_lone_surrogate_is_a_generic_problem(panel_app, http) -> None:
    # Raw JSON: the escaped lone surrogate is legal JSON text but not encodable UTF-8.
    body = b'{"email": "\\ud800@example.edu.tr", "password": "some password here"}'
    response = await http.post(LOGIN, content=body, headers={**CSRF, "content-type": "application/json"})
    assert_problem(response, 422)


def test_lookup_safe_rejects_what_postgres_cannot_take() -> None:
    from app.services.auth.login import lookup_safe

    assert lookup_safe("owner@example.edu.tr")
    assert lookup_safe("öğrenci@example.edu.tr")
    assert not lookup_safe("a" + chr(0) + "b@x.tr")
    assert not lookup_safe(chr(0xD800) + "@x.tr")


async def test_refresh_responses_carry_rate_limit_headers(panel_app, http) -> None:
    """Regression: only the refused refresh carried RateLimit-* headers (API-004)."""
    uid, email = await make_account(panel_app)
    signed_in = await login(http, email)
    refresh = cookie_value(set_cookies(signed_in)[REFRESH_COOKIE])
    ok = await http.post("/admin/api/auth/refresh", headers={**CSRF, **cookies(refresh=refresh)})
    bad = await http.post("/admin/api/auth/refresh", headers={**CSRF, **cookies(refresh="A" * 43)})
    assert ok.status_code == 204 and bad.status_code == 401
    assert ok.headers["RateLimit-Limit"] == bad.headers["RateLimit-Limit"] == "30"
    assert int(ok.headers["RateLimit-Remaining"]) == int(bad.headers["RateLimit-Remaining"]) + 1


async def test_login_without_a_client_address_fails_closed(panel_app) -> None:
    """Regression: a missing peer address put every client into one shared bucket."""
    from app.errors import ProblemError

    with pytest.raises(ProblemError) as raised:
        await panel_app.state.login.login("x@example.edu.tr", "some password", ip=None, user_agent=None)
    assert raised.value.status == 503
