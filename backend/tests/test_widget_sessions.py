# covers: SEC-092, SEC-061, SEC-064, SEC-065, SEC-090, API-003
"""Widget sessions: opening, renewal, bindings and refusals (#94)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import httpx
import pytest

from app.providers.fakes import FakeHumanCheck
from app.services.limits.human import HumanGate
from app.services.widgets.sessions import MAX_CHAIN, SESSION_TTL, TOKEN_LENGTH, origin_digest
from tests.test_members import join, new_institution, req
from tests.test_platform_invites import gate_open  # noqa: F401  (fixture)
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]

EMBED = "https://www.ytu.edu.tr"
SUBJECT = "s" * 22


def chat_origin(panel_app) -> str:
    return panel_app.state.widget_sessions._rules.chat_origin


# Turnstile tokens are single-use and their claims outlive a test in Redis: each test's token
# names map to fresh values.
_TOKENS: dict[str, str] = {}


def human(panel_app, redis_client, *tokens: str) -> FakeHumanCheck:
    """A fake Turnstile accepting `tokens`, solved on the chat page's host."""
    host = httpx.URL(chat_origin(panel_app)).host
    _TOKENS.clear()
    _TOKENS.update({name: f"{name}-{uuid.uuid4().hex}" for name in tokens})
    check = FakeHumanCheck(valid_tokens=frozenset(_TOKENS.values()), hostname=host)
    # The interactive widget for "always ask" accepts nothing unless a test gives it tokens.
    always = FakeHumanCheck(valid_tokens=frozenset(), hostname=host)
    panel_app.state.widget_sessions._gates = {"invisible": HumanGate(check, redis_client), "always": HumanGate(always, redis_client)}
    return check


async def widget(http, panel_app, clock, superuser_conn, **body) -> tuple[uuid.UUID, str, dict]:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    created = (await req(http, "POST", f"/{pid}/widgets", owner, {"name": "W", "allowed_origins": [EMBED], **body})).json()
    return iid, pid, created


async def open_session(http, panel_app, key: str, *, token: str = "fake-ok", embed: str | None = EMBED,
                       subject: str = SUBJECT, origin: str | None = "chat") -> httpx.Response:
    headers = {}
    if origin == "chat":
        headers["Origin"] = chat_origin(panel_app)
    elif origin is not None:
        headers["Origin"] = origin
    body = {"key": key, "embed_origin": embed, "subject_id": subject, "human_check_token": _TOKENS.get(token, token)}
    return await http.post("/v1/widget/sessions", json=body, headers=headers)


async def refresh(http, panel_app, token: str, origin: str | None = "chat") -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"}
    if origin:
        headers["Origin"] = chat_origin(panel_app) if origin == "chat" else origin
    return await http.post("/v1/widget/sessions/refresh", headers=headers)


# --- opening -------------------------------------------------------------------------------------------


async def test_a_session_opens_with_every_proof(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn, usage_limit={"question_allowance": 7})
    check = human(panel_app, redis_client, "fake-ok")
    response = await open_session(http, panel_app, created["key"])
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert len(body["session_token"]) == TOKEN_LENGTH and body["usage"]["remaining"] == 7
    claims = panel_app.state.widget_sessions._codec.decode(body["session_token"], now=clock())
    assert claims.expires_at - claims.issued_at == SESSION_TTL and claims.origin == origin_digest(EMBED)
    assert body["expires_in"] == SESSION_TTL.total_seconds()  # the page's refresh timer, clock-free
    assert SUBJECT.encode() not in bytes.fromhex(claims.subject_hex) and check.calls == ["widget_session"]
    assert SUBJECT not in response.text and created["key"] not in response.text


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"origin": None}, 403, "origin_not_allowed"),
        ({"origin": "https://www.ytu.edu.tr"}, 403, "origin_not_allowed"),
        ({"embed": "https://evil.example"}, 403, "origin_not_allowed"),
        ({"embed": "https://evil.example/www.ytu.edu.tr"}, 403, "origin_not_allowed"),
        ({"embed": "http://www.ytu.edu.tr/sayfa"}, 403, "origin_not_allowed"),
        ({"embed": "http://www.ytu.edu.tr"}, 403, "origin_not_allowed"),
        ({"embed": None}, 403, "origin_not_allowed"),
        ({"token": "fake-wrong"}, 403, "human_check_failed"),
        ({"subject": "short"}, 400, "invalid_request"),
        ({"subject": "s" * 21 + "!"}, 400, "invalid_request"),
    ],
)
async def test_each_missing_proof_refuses(panel_app, http, clock, superuser_conn, redis_client, change, status, code) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-ok")
    response = await open_session(http, panel_app, created["key"], **change)
    assert_problem(response, status)
    assert response.json()["code"] == code


async def test_bad_keys_are_one_generic_401(panel_app, http, clock, superuser_conn, redis_client) -> None:
    from app.services.widgets.keys import PublishableKeys

    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-ok")
    stranger = PublishableKeys(b"x" * 32, live=False).new()[0]  # well formed, never issued
    live = PublishableKeys(b"x" * 32, live=True).new()[0]
    typo = created["key"][:-1] + ("A" if created["key"][-1] != "A" else "B")
    bodies = set()
    for key in (stranger, live, typo, "pk_test_x", "sk_live_" + "a" * 28):
        response = await open_session(http, panel_app, key)
        assert_problem(response, 401)
        body = response.json()
        body.pop("request_id", None)
        bodies.add(json.dumps(body, sort_keys=True))
    assert len(bodies) == 1


async def test_direct_access_needs_the_widget_setting(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, pid, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a", "fake-b")
    assert_problem(await open_session(http, panel_app, created["key"], embed=None, token="fake-a"), 403)
    await superuser_conn.execute("UPDATE widgets SET direct_access = true WHERE public_id = $1", created["widget"]["id"])
    response = await open_session(http, panel_app, created["key"], embed=None, token="fake-b")
    assert response.status_code == 201, response.text
    claims = panel_app.state.widget_sessions._codec.decode(response.json()["session_token"], now=clock())
    assert claims.origin == origin_digest(None)


async def test_a_disabled_widget_or_suspended_institution_opens_nothing(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a", "fake-b")
    await superuser_conn.execute("UPDATE widgets SET status = 'disabled' WHERE public_id = $1", created["widget"]["id"])
    assert_problem(await open_session(http, panel_app, created["key"], token="fake-a"), 401)
    await superuser_conn.execute("UPDATE widgets SET status = 'active' WHERE public_id = $1", created["widget"]["id"])
    await superuser_conn.execute("UPDATE institutions SET status = 'suspended' WHERE id = $1", iid)
    assert_problem(await open_session(http, panel_app, created["key"], token="fake-b"), 401)


async def test_no_human_check_configured_is_503(panel_app, http, clock, superuser_conn) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    panel_app.state.widget_sessions._gates = {"invisible": None, "always": None}
    assert_problem(await open_session(http, panel_app, created["key"]), 503)


async def test_session_opening_is_limited_per_address(panel_app, http, clock, superuser_conn, redis_client) -> None:
    from dataclasses import replace

    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a", "fake-b", "fake-c")
    service = panel_app.state.widget_sessions
    service._rules = replace(service._rules, open_ip_limit_per_minute=2)
    assert (await open_session(http, panel_app, created["key"], token="fake-a")).status_code == 201
    assert (await open_session(http, panel_app, created["key"], token="fake-b")).status_code == 201
    limited = await open_session(http, panel_app, created["key"], token="fake-c")
    assert_problem(limited, 429)
    assert "retry-after" in limited.headers


async def test_the_session_reports_what_the_subject_has_left(panel_app, http, clock, superuser_conn, redis_client) -> None:
    from app.services.limits.tiers import spend_question

    _, _, created = await widget(http, panel_app, clock, superuser_conn, usage_limit={"question_allowance": 3})
    human(panel_app, redis_client, "fake-a", "fake-b")
    first = (await open_session(http, panel_app, created["key"], token="fake-a")).json()
    service = panel_app.state.widget_sessions
    claims = service._codec.decode(first["session_token"], now=clock())
    await spend_question(
        service._tiers, clock, subject=claims.subject_hex, ip="198.51.100.20", widget_id=created["widget"]["id"],
        bot_id="bot_x", allowance=(3, timedelta(hours=6)), zone="Europe/Istanbul",
    )
    second = (await open_session(http, panel_app, created["key"], token="fake-b")).json()
    assert second["usage"]["remaining"] == 2
    other = (await refresh(http, panel_app, first["session_token"])).json()
    assert other["usage"]["remaining"] == 2


# --- renewal and use ---------------------------------------------------------------------------------------


async def test_a_session_renews_silently_with_its_bindings(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    check = human(panel_app, redis_client, "fake-a")
    token = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["session_token"]
    codec = panel_app.state.widget_sessions._codec
    before = codec.decode(token, now=clock())
    clock.advance(timedelta(minutes=10))
    renewed = await refresh(http, panel_app, token)
    assert renewed.status_code == 201, renewed.text
    after = codec.decode(renewed.json()["session_token"], now=clock())
    assert (after.widget_id, after.subject, after.origin, after.started_at) == (
        before.widget_id, before.subject, before.origin, before.started_at
    )
    assert after.expires_at > before.expires_at and check.calls == ["widget_session"]


async def test_renewal_refuses_expired_forged_and_foreign_origin_tokens(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    token = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["session_token"]
    assert_problem(await refresh(http, panel_app, token, origin="https://www.ytu.edu.tr"), 403)
    assert_problem(await refresh(http, panel_app, token, origin=None), 403)
    tampered = token[:10] + ("A" if token[10] != "A" else "B") + token[11:]
    assert_problem(await refresh(http, panel_app, tampered), 401)
    assert_problem(await http.post("/v1/widget/sessions/refresh", headers={"Origin": chat_origin(panel_app)}), 401)
    clock.advance(SESSION_TTL + timedelta(seconds=1))
    assert_problem(await refresh(http, panel_app, token), 401)


async def test_a_renewal_chain_ends_after_the_cap(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    token = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["session_token"]
    codec = panel_app.state.widget_sessions._codec
    started = codec.decode(token, now=clock()).started_at
    while True:
        clock.advance(SESSION_TTL - timedelta(minutes=1))
        response = await refresh(http, panel_app, token)
        if response.status_code != 201:
            break
        token = response.json()["session_token"]
        claims = codec.decode(token, now=clock())
        assert claims.expires_at <= started + MAX_CHAIN
        assert abs(response.json()["expires_in"] - (claims.expires_at - claims.issued_at).total_seconds()) <= 1
    assert_problem(response, 401)
    assert clock() - started <= MAX_CHAIN + SESSION_TTL


async def test_a_session_ends_when_its_widget_is_disabled(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    token = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["session_token"]
    await superuser_conn.execute("UPDATE widgets SET status = 'disabled' WHERE public_id = $1", created["widget"]["id"])
    assert_problem(await refresh(http, panel_app, token), 401)


async def test_a_rotated_key_ends_running_sessions_and_opens_no_new_one(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, pid, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a", "fake-b")
    token = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["session_token"]
    new_hash = panel_app.state.widgets._keys.digest(panel_app.state.widgets._keys.new()[0])
    await superuser_conn.execute("UPDATE widgets SET key_hash = $1 WHERE public_id = $2", new_hash, created["widget"]["id"])
    assert_problem(await open_session(http, panel_app, created["key"], token="fake-b"), 401)
    assert_problem(await refresh(http, panel_app, token), 401)


# --- config and the platform switch -------------------------------------------------------------------------


async def test_config_tells_the_page_how_to_run_the_human_check(panel_app, http, clock, superuser_conn) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    body = (await http.get(f"/v1/widget/{created['widget']['id']}/config")).json()
    assert body["human_check"] == {"mode": "invisible", "site_key": panel_app.state.settings.turnstile_site_key}


@pytest.mark.parametrize("role", ["admin", "support"])
async def test_only_platform_admins_switch_always_ask(panel_app, http, clock, superuser_conn, gate_open, role) -> None:
    from tests.test_platform_invites import call, make_staff

    iid, pid, created = await widget(http, panel_app, clock, superuser_conn)
    staff = await make_staff(panel_app, http, clock, superuser_conn, role)
    wid = created["widget"]["id"]
    response = await call(http, "PUT", f"/institutions/{pid}/widgets/{wid}/human-check", staff.access, {"mode": "always"})
    mode = await superuser_conn.fetchval("SELECT human_check_mode FROM widgets WHERE public_id = $1", wid)
    if role == "admin":
        assert response.status_code == 200, response.text
        assert mode == "always"
        config = (await http.get(f"/v1/widget/{wid}/config")).json()
        assert config["human_check"]["mode"] == "always"
        actions = await superuser_conn.fetch(
            "SELECT actor_type, metadata FROM audit_log WHERE institution_id = $1 AND action = 'widget.human_check_mode'", iid
        )
        assert [(r["actor_type"], json.loads(r["metadata"])) for r in actions] == [("staff", {"mode": "always"})]
    else:
        assert_problem(response, 403)
        assert mode == "invisible"


async def test_the_panel_cannot_switch_always_ask(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    wid = (await req(http, "POST", f"/{pid}/widgets", owner, {"name": "W"})).json()["widget"]["id"]
    response = await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"human_check_mode": "invisible"})
    assert response.status_code in (400, 422)


async def test_a_foreign_widget_cannot_be_switched_through_another_institution(panel_app, http, clock, superuser_conn, gate_open) -> None:
    from tests.test_platform_invites import call, make_staff

    _, pid, _ = await widget(http, panel_app, clock, superuser_conn)
    _, _, other = await widget(http, panel_app, clock, superuser_conn)
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    response = await call(
        http, "PUT", f"/institutions/{pid}/widgets/{other['widget']['id']}/human-check", staff.access, {"mode": "always"}
    )
    assert_problem(response, 404)


# --- review round 1 ----------------------------------------------------------------------------------------


async def test_always_ask_takes_only_tokens_of_the_interactive_widget(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-invisible", "fake-again")
    await superuser_conn.execute("UPDATE widgets SET human_check_mode = 'always' WHERE public_id = $1", created["widget"]["id"])
    # A client ignoring the config solves the invisible widget: refused.
    assert_problem(await open_session(http, panel_app, created["key"], token="fake-invisible"), 403)
    host = httpx.URL(chat_origin(panel_app)).host
    interactive = FakeHumanCheck(valid_tokens=frozenset({_TOKENS["fake-again"]}), hostname=host)
    panel_app.state.widget_sessions._gates["always"] = HumanGate(interactive, redis_client)
    assert (await open_session(http, panel_app, created["key"], token="fake-again")).status_code == 201


async def test_always_ask_without_the_interactive_widget_opens_nothing(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-ok")
    panel_app.state.widget_sessions._gates["always"] = None
    await superuser_conn.execute("UPDATE widgets SET human_check_mode = 'always' WHERE public_id = $1", created["widget"]["id"])
    assert_problem(await open_session(http, panel_app, created["key"]), 503)


async def test_config_gives_the_site_key_of_the_widget_mode(panel_app, http, clock, superuser_conn) -> None:
    panel_app.state.settings = panel_app.state.settings.model_copy(
        update={"turnstile_site_key": "0xINVISIBLE", "turnstile_always_site_key": "0xINTERACTIVE"}
    )
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    wid = created["widget"]["id"]
    assert (await http.get(f"/v1/widget/{wid}/config")).json()["human_check"]["site_key"] == "0xINVISIBLE"
    await superuser_conn.execute("UPDATE widgets SET human_check_mode = 'always' WHERE public_id = $1", wid)
    assert (await http.get(f"/v1/widget/{wid}/config")).json()["human_check"] == {"mode": "always", "site_key": "0xINTERACTIVE"}


async def test_the_panel_and_the_session_gate_share_one_key_hasher(panel_app) -> None:
    assert panel_app.state.widgets._keys is panel_app.state.widget_sessions._keys


async def test_renewals_are_limited_per_address(panel_app, http, clock, superuser_conn, redis_client) -> None:
    from dataclasses import replace

    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    token = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["session_token"]
    service = panel_app.state.widget_sessions
    service._rules = replace(service._rules, open_ip_limit_per_minute=2)
    assert (await refresh(http, panel_app, token)).status_code == 201
    assert (await refresh(http, panel_app, token)).status_code == 201
    assert_problem(await refresh(http, panel_app, token), 429)


async def test_cors_allows_only_the_chat_origin_and_only_on_the_chat_gate(panel_app, http) -> None:
    preflight = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type,authorization"}
    ok = await http.options("/v1/widget/sessions", headers={"Origin": chat_origin(panel_app), **preflight})
    assert ok.status_code == 200
    assert ok.headers["access-control-allow-origin"] == chat_origin(panel_app)
    assert "access-control-allow-credentials" not in ok.headers
    evil = await http.options("/v1/widget/sessions", headers={"Origin": "https://evil.example", **preflight})
    assert "access-control-allow-origin" not in evil.headers
    panel = await http.options("/admin/api/institutions", headers={"Origin": chat_origin(panel_app), **preflight})
    assert "access-control-allow-origin" not in panel.headers
    simple = await http.get("/v1/widget/wdg_x/config", headers={"Origin": chat_origin(panel_app)})
    assert simple.headers["access-control-allow-origin"] == chat_origin(panel_app)
    assert "retry-after" in simple.headers.get("access-control-expose-headers", "").lower()


# --- review round 2 ----------------------------------------------------------------------------------------


async def test_a_removed_origin_ends_its_sessions(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    token = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["session_token"]
    await superuser_conn.execute(
        "UPDATE widgets SET allowed_origins = '{https://other.ytu.edu.tr}' WHERE public_id = $1", created["widget"]["id"]
    )
    assert_problem(await refresh(http, panel_app, token), 401)
    from app.errors import ProblemError

    with pytest.raises(ProblemError):
        await panel_app.state.widget_sessions.authenticate(token)


async def test_turning_direct_access_off_ends_direct_sessions(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn, direct_access=True)
    human(panel_app, redis_client, "fake-a")
    token = (await open_session(http, panel_app, created["key"], token="fake-a", embed=None)).json()["session_token"]
    assert (await refresh(http, panel_app, token)).status_code == 201
    await superuser_conn.execute("UPDATE widgets SET direct_access = false WHERE public_id = $1", created["widget"]["id"])
    assert_problem(await refresh(http, panel_app, token), 401)


async def test_switching_to_always_ask_ends_invisible_sessions_but_not_interactive_ones(
    panel_app, http, clock, superuser_conn, redis_client
) -> None:
    _, _, invisible_widget = await widget(http, panel_app, clock, superuser_conn)
    _, _, interactive_widget = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a", "fake-b")
    invisible = (await open_session(http, panel_app, invisible_widget["key"], token="fake-a")).json()["session_token"]
    await superuser_conn.execute("UPDATE widgets SET human_check_mode = 'always' WHERE public_id = $1", invisible_widget["widget"]["id"])
    assert_problem(await refresh(http, panel_app, invisible), 401)
    await superuser_conn.execute(
        "UPDATE widgets SET human_check_mode = 'always' WHERE public_id = $1", interactive_widget["widget"]["id"]
    )
    host = httpx.URL(chat_origin(panel_app)).host
    panel_app.state.widget_sessions._gates["always"] = HumanGate(
        FakeHumanCheck(valid_tokens=frozenset({_TOKENS["fake-b"]}), hostname=host), redis_client
    )
    interactive = (await open_session(http, panel_app, interactive_widget["key"], token="fake-b")).json()["session_token"]
    renewed = await refresh(http, panel_app, interactive)
    assert renewed.status_code == 201
    claims = panel_app.state.widget_sessions._codec.decode(renewed.json()["session_token"], now=clock())
    assert claims.mode == "always"


def test_a_staging_chat_origin_over_http_boots(strong_secrets) -> None:
    from app.config import Environment, Settings
    from app.main import canonical_chat_origin

    for origin in ("http://localhost:8081", "http://chat.staging.internal:8081", "http://192.168.1.5:8081"):
        staging = Settings(
            justbot_env=Environment.STAGING, public_chat_origin=origin, provider_mode="real",
            gemini_api_key="test-key", llm_model_id="gemini-3-test-llm-001", embedding_model_id="test-embedding-001",
            **strong_secrets,
        )
        assert canonical_chat_origin(staging) == origin


def test_embedding_origins_still_take_http_only_on_localhost() -> None:
    from app.errors import ProblemError
    from app.services.widgets.fields import canonical_origin

    with pytest.raises(ProblemError):
        canonical_origin("http://chat.staging.internal", allow_local_http=True)


@pytest.mark.parametrize("field", ["secret", "site"])
def test_the_two_turnstile_widgets_must_differ(strong_secrets, field) -> None:
    from pydantic import ValidationError

    from app.config import Environment, Settings

    same = {"turnstile_secret_key": "0xSAME", "turnstile_always_secret_key": "0xSAME"} if field == "secret" else {
        "turnstile_site_key": "0xSAME", "turnstile_always_site_key": "0xSAME"
    }
    with pytest.raises(ValidationError):
        Settings(justbot_env=Environment.TEST, **same, **strong_secrets)


# --- review round 4 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("referrer", ["https://www.ytu.edu.tr/", "https://www.ytu.edu.tr/bolum/sayfa?x=1#y", "https://WWW.ytu.edu.tr:443/a"])
async def test_a_referrer_url_counts_as_its_origin(panel_app, http, clock, superuser_conn, redis_client, referrer) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    assert (await open_session(http, panel_app, created["key"], token="fake-a", embed=referrer)).status_code == 201


@pytest.mark.parametrize("bad", ["https://evil.example/www.ytu.edu.tr", "https://user@www.ytu.edu.tr/", "https://www.ytu.edu.tr.evil.example/"])
async def test_a_referrer_of_another_site_is_refused(panel_app, http, clock, superuser_conn, redis_client, bad) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    assert_problem(await open_session(http, panel_app, created["key"], token="fake-a", embed=bad), 403)


async def test_an_empty_referrer_is_direct_access(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, closed = await widget(http, panel_app, clock, superuser_conn)
    _, _, direct = await widget(http, panel_app, clock, superuser_conn, direct_access=True)
    human(panel_app, redis_client, "fake-a", "fake-b")
    assert_problem(await open_session(http, panel_app, closed["key"], token="fake-a", embed=""), 403)
    assert (await open_session(http, panel_app, direct["key"], token="fake-b", embed="")).status_code == 201


# --- review round 5 ----------------------------------------------------------------------------------------


async def test_a_fresh_subject_has_no_reset_time(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    usage = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["usage"]
    assert usage == {"remaining": 10, "resets_at": None}


async def test_peek_reports_the_reset_hit_would_wait_for(redis_client, clock) -> None:
    from datetime import timedelta

    from app.services.limits.tiers import Tier, TieredLimiter

    limiter = TieredLimiter(redis_client, clock)
    window = timedelta(hours=24)
    key = f"peek-{uuid.uuid4().hex}"
    for _ in range(10):
        await limiter.hit([Tier("subject", key, 10, window)])
        clock.advance(timedelta(minutes=1))
    lowered = [Tier("subject", key, 5, window)]
    peek = await limiter.peek(lowered)
    refused = await limiter.hit(lowered)
    assert not refused.allowed
    assert peek.remaining == 0
    assert peek.reset_ms == refused.reset_ms
    assert (await limiter.peek([Tier("subject", f"fresh-{uuid.uuid4().hex}", 5, window)])).reset_ms == -1


# --- review round 6 ----------------------------------------------------------------------------------------


async def test_session_limiter_keys_hold_no_client_address(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    human(panel_app, redis_client, "fake-a")
    token = (await open_session(http, panel_app, created["key"], token="fake-a")).json()["session_token"]
    assert (await refresh(http, panel_app, token)).status_code == 201
    keys = [k async for k in redis_client.scan_iter(match="*widget_*:ip:*")]
    assert keys
    assert not any("198.51.100" in (k.decode() if isinstance(k, bytes) else k) for k in keys)


@pytest.mark.parametrize("origin", ["https://uni.edu/chat", "http://justbot_chat:8081"])
def test_a_chat_origin_the_gate_cannot_compare_fails_in_settings(strong_secrets, origin) -> None:
    from pydantic import ValidationError

    from app.config import Environment, Settings

    with pytest.raises(ValidationError, match="PUBLIC_CHAT_ORIGIN"):
        Settings(justbot_env=Environment.TEST, public_chat_origin=origin, **strong_secrets)
