# covers: SEC-044, SEC-045, SEC-046
"""Mandatory TOTP end to end: real login, real Postgres and Redis, frozen clock."""

from __future__ import annotations

import base64
import logging
from datetime import timedelta

import httpx
import pytest
from fastapi import Depends

from app.security.panel_auth import ACCESS_COOKIE, recent_mfa_session
from app.services.auth import totp
from tests.test_panel_login import login, make_account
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

MFA = "/admin/api/auth/mfa"


def decode_secret(b32: str) -> bytes:
    return base64.b32decode(b32 + "=" * (-len(b32) % 8))


def code_now(secret: bytes, clock) -> str:
    return totp.hotp(secret, totp.step_at(clock.now.timestamp()))


async def signed_in(http: httpx.AsyncClient, email: str) -> str:
    """A fresh login; returns its access token (MFA still open)."""
    response = await login(http, email)
    assert response.status_code == 200, response.text
    return cookie_value(set_cookies(response)[ACCESS_COOKIE])


async def post(http: httpx.AsyncClient, path: str, access: str, body: dict | None = None) -> httpx.Response:
    return await http.post(MFA + path, json=body, headers={**CSRF, **cookies(access=access)})


async def enroll(http: httpx.AsyncClient, email: str, clock) -> tuple[bytes, list[str], str]:
    access = await signed_in(http, email)
    setup = await post(http, "/totp/setup", access)
    assert setup.status_code == 200, setup.text
    secret = decode_secret(setup.json()["secret"])
    confirmed = await post(http, "/totp/confirm", access, {"code": code_now(secret, clock)})
    assert confirmed.status_code == 200, confirmed.text
    return secret, confirmed.json()["recovery_codes"], access


async def sessions_status(http: httpx.AsyncClient, access: str) -> int:
    return (await http.get("/admin/api/sessions", headers=cookies(access=access))).status_code


# --- enrolment ------------------------------------------------------------------


async def test_panel_is_closed_until_totp_is_enrolled(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    access = await signed_in(http, email)
    assert await sessions_status(http, access) == 403
    # Verification needs an enrolled TOTP; recovery codes do not exist yet.
    assert_problem(await post(http, "/totp/verify", access, {"code": "123456"}), 409)
    assert_problem(await post(http, "/step-up", access, {"code": "123456"}), 403)

    setup = await post(http, "/totp/setup", access)
    secret = decode_secret(setup.json()["secret"])
    assert setup.json()["otpauth_uri"].startswith("otpauth://totp/")
    assert await sessions_status(http, access) == 403  # setup alone opens nothing

    wrong = await post(http, "/totp/confirm", access, {"code": "000000" if code_now(secret, clock) != "000000" else "111111"})
    assert_problem(wrong, 400)
    assert wrong.json()["code"] == "invalid_mfa_code"
    assert await sessions_status(http, access) == 403

    confirmed = await post(http, "/totp/confirm", access, {"code": code_now(secret, clock)})
    assert confirmed.status_code == 200
    codes = confirmed.json()["recovery_codes"]
    assert len(codes) == len(set(codes)) == 10
    assert await sessions_status(http, access) == 200

    # Enrolled: a second setup or confirmation is refused.
    assert_problem(await post(http, "/totp/setup", access), 409)
    clock.advance(timedelta(seconds=30))
    assert_problem(await post(http, "/totp/confirm", access, {"code": code_now(secret, clock)}), 409)


async def test_next_login_reports_verify_and_needs_the_code(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    secret, _, _ = await enroll(http, email, clock)
    clock.advance(timedelta(seconds=30))
    response = await login(http, email)
    assert response.json() == {"mfa": "verify"}
    access = cookie_value(set_cookies(response)[ACCESS_COOKIE])
    assert await sessions_status(http, access) == 403
    assert_problem(await post(http, "/totp/setup", access), 409)  # cannot re-enrol with a password alone
    verified = await post(http, "/totp/verify", access, {"code": code_now(secret, clock)})
    assert verified.status_code == 204
    assert await sessions_status(http, access) == 200


async def test_totp_replay(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    secret, _, _ = await enroll(http, email, clock)
    clock.advance(timedelta(seconds=30))
    code = code_now(secret, clock)
    first = await signed_in(http, email)
    assert (await post(http, "/totp/verify", first, {"code": code})).status_code == 204
    # The same code, still inside its step and from another session, is refused.
    second = await signed_in(http, email)
    replay = await post(http, "/totp/verify", second, {"code": code})
    assert_problem(replay, 400)
    assert await sessions_status(http, second) == 403
    # An older step inside the drift window is refused too; the next step works.
    previous = totp.hotp(secret, totp.step_at(clock.now.timestamp()) - 1)
    assert_problem(await post(http, "/totp/verify", second, {"code": previous}), 400)
    clock.advance(timedelta(seconds=30))
    assert (await post(http, "/totp/verify", second, {"code": code_now(secret, clock)})).status_code == 204


async def test_code_from_the_enrolment_step_cannot_be_reused(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    secret, _, _ = await enroll(http, email, clock)
    access = await signed_in(http, email)
    assert_problem(await post(http, "/totp/verify", access, {"code": code_now(secret, clock)}), 400)


# --- recovery codes -----------------------------------------------------------


async def test_recovery_code_works_once(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    _, codes, _ = await enroll(http, email, clock)
    first = await signed_in(http, email)
    used = await post(http, "/recovery", first, {"code": codes[0].lower().replace("-", "")})
    assert used.status_code == 200
    assert used.json() == {"remaining_recovery_codes": 9}
    assert await sessions_status(http, first) == 200
    second = await signed_in(http, email)
    assert_problem(await post(http, "/recovery", second, {"code": codes[0]}), 400)
    assert_problem(await post(http, "/recovery", second, {"code": "AAAAA-AAAAA"}), 400)
    assert await sessions_status(http, second) == 403
    assert (await post(http, "/recovery", second, {"code": codes[1]})).json() == {"remaining_recovery_codes": 8}


async def test_recovery_codes_of_another_user_do_not_work(panel_app, http, clock) -> None:
    _, alice = await make_account(panel_app)
    _, bob = await make_account(panel_app)
    _, alice_codes, _ = await enroll(http, alice, clock)
    clock.advance(timedelta(seconds=30))
    await enroll(http, bob, clock)
    bob_session = await signed_in(http, bob)
    assert_problem(await post(http, "/recovery", bob_session, {"code": alice_codes[0]}), 400)


# --- step-up --------------------------------------------------------------------


@pytest.fixture
def sensitive_route(panel_app):
    @panel_app.post("/admin/api/test/sensitive", dependencies=[Depends(recent_mfa_session)])
    async def sensitive() -> dict[str, bool]:
        return {"ok": True}

    return "/admin/api/test/sensitive"


async def test_eleven_minute_old_mfa_is_not_enough_for_a_sensitive_action(panel_app, http, clock, sensitive_route) -> None:
    _, email = await make_account(panel_app)
    secret, _, access = await enroll(http, email, clock)
    headers = {**CSRF, **cookies(access=access)}
    assert (await http.post(sensitive_route, headers=headers)).status_code == 200
    clock.advance(timedelta(minutes=9, seconds=59))
    assert (await http.post(sensitive_route, headers=headers)).status_code == 200
    clock.advance(timedelta(minutes=1, seconds=1))  # 11 minutes since the TOTP check
    refused = await http.post(sensitive_route, headers=headers)
    assert_problem(refused, 403)
    assert refused.json()["code"] == "step_up_required"
    # Ordinary panel routes still work; only the sensitive one needs a fresh check.
    assert await sessions_status(http, access) == 200

    stepped = await post(http, "/step-up", access, {"code": code_now(secret, clock)})
    assert stepped.status_code == 204
    assert (await http.post(sensitive_route, headers=headers)).status_code == 200


async def test_step_up_needs_a_full_session(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    secret, _, _ = await enroll(http, email, clock)
    clock.advance(timedelta(seconds=30))
    pending = await signed_in(http, email)
    assert_problem(await post(http, "/step-up", pending, {"code": code_now(secret, clock)}), 403)


async def test_step_up_state_survives_refresh(panel_app, http, clock, sensitive_route) -> None:
    _, email = await make_account(panel_app)
    response = await login(http, email)
    access = cookie_value(set_cookies(response)[ACCESS_COOKIE])
    refresh = cookie_value(set_cookies(response)["__Host-jb_refresh"])
    setup = await post(http, "/totp/setup", access)
    secret = decode_secret(setup.json()["secret"])
    await post(http, "/totp/confirm", access, {"code": code_now(secret, clock)})
    rotated = await http.post("/admin/api/auth/refresh", headers={**CSRF, **cookies(refresh=refresh)})
    new_access = cookie_value(set_cookies(rotated)[ACCESS_COOKIE])
    assert (await http.post(sensitive_route, headers={**CSRF, **cookies(access=new_access)})).status_code == 200


# --- throttling and secrecy -------------------------------------------------------


async def test_code_attempts_are_rate_limited(panel_app, http, clock) -> None:
    _, email = await make_account(panel_app)
    secret, _, _ = await enroll(http, email, clock)
    clock.advance(timedelta(seconds=30))
    access = await signed_in(http, email)
    good = code_now(secret, clock)
    bad = "000000" if good != "000000" else "111111"
    for _ in range(4):
        assert_problem(await post(http, "/totp/verify", access, {"code": bad}), 400)
    # The fifth attempt still runs (and fails); then the lock holds, even for the right code.
    assert_problem(await post(http, "/totp/verify", access, {"code": bad}), 400)
    locked = await post(http, "/totp/verify", access, {"code": good})
    assert_problem(locked, 429)
    assert locked.headers["Retry-After"] == "60"
    assert_problem(await post(http, "/recovery", access, {"code": "AAAAA-AAAAA"}), 429)
    clock.advance(timedelta(minutes=1))
    assert (await post(http, "/totp/verify", access, {"code": code_now(secret, clock)})).status_code == 204


async def test_secret_never_appears_in_logs_or_later_responses(panel_app, http, clock, caplog, superuser_conn) -> None:
    caplog.set_level(logging.DEBUG)
    uid, email = await make_account(panel_app)
    access = await signed_in(http, email)
    setup = (await post(http, "/totp/setup", access)).json()
    secret = decode_secret(setup["secret"])
    confirmed = (await post(http, "/totp/confirm", access, {"code": code_now(secret, clock)})).json()
    clock.advance(timedelta(seconds=30))
    later = await signed_in(http, email)
    responses = [
        await post(http, "/totp/verify", later, {"code": code_now(secret, clock)}),
        await http.get("/admin/api/sessions", headers=cookies(access=later)),
        await post(http, "/totp/setup", later),
    ]
    forbidden = [setup["secret"], setup["otpauth_uri"], *confirmed["recovery_codes"]]
    for value in forbidden:
        assert value not in caplog.text
        for response in responses:
            assert value not in response.text
    # At rest the secret is sealed and the recovery codes are keyed hashes.
    stored = await superuser_conn.fetchval("SELECT totp_secret_enc FROM users WHERE id = $1", uid)
    assert secret not in stored and setup["secret"].encode() not in stored
    hashes = [r["code_hash"] for r in await superuser_conn.fetch("SELECT code_hash FROM recovery_codes WHERE user_id = $1", uid)]
    assert len(hashes) == 10
    assert not any(code.replace("-", "").encode() in h for code in confirmed["recovery_codes"] for h in hashes)


async def test_sealed_secret_moved_to_another_user_does_not_verify(panel_app, http, clock, superuser_conn) -> None:
    alice_id, alice = await make_account(panel_app)
    bob_id, bob = await make_account(panel_app)
    alice_secret, _, _ = await enroll(http, alice, clock)
    clock.advance(timedelta(seconds=30))
    await enroll(http, bob, clock)
    await superuser_conn.execute(
        "UPDATE users SET totp_secret_enc = (SELECT totp_secret_enc FROM users WHERE id = $1) WHERE id = $2",
        alice_id,
        bob_id,
    )
    clock.advance(timedelta(seconds=30))
    bob_session = await signed_in(http, bob)
    assert_problem(await post(http, "/totp/verify", bob_session, {"code": code_now(alice_secret, clock)}), 400)


async def test_codes_shape_is_validated(panel_app, http) -> None:
    _, email = await make_account(panel_app)
    access = await signed_in(http, email)
    for body in ({"code": "12345"}, {"code": "abcdef"}, {"code": "1234567"}, {}, {"code": "123456", "extra": 1}):
        assert_problem(await post(http, "/totp/verify", access, body), 422)
