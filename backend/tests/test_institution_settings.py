# covers: SEC-002, SEC-030, SEC-045, SEC-049, SEC-132, API-060
"""An institution's own settings (#113, Spec 05 section 6.1): owners read and change the
student-number format and the conversation retention period; nobody else can. The format reaches
the input masking and the output guard on the next question; a shorter period brings existing
conversations forward, within the institution only, and never extends one."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest

from app.services.rag import orchestrator as orchestrator_module
from tests.content_seed import seed_content
from tests.test_chat_messages import ask, events
from tests.test_chat_messages import setup as chat_setup
from tests.test_console import path as console_path
from tests.test_console import setup as console_setup
from tests.test_conversations import conversation
from tests.test_members import join, new_institution, req
from tests.test_panel_mfa import code_now, post as mfa_post
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db]

STUDENT = "20211234"


async def settings_row(conn, iid: uuid.UUID) -> tuple[str | None, int]:
    row = await conn.fetchrow("SELECT student_number_format, conversation_retention_days FROM institutions WHERE id = $1", iid)
    return row["student_number_format"], row["conversation_retention_days"]


async def expiries(conn, iid: uuid.UUID) -> dict[str, tuple]:
    rows = await conn.fetch("SELECT public_id, started_at, expires_at FROM conversations WHERE institution_id = $1", iid)
    return {r["public_id"]: (r["started_at"], r["expires_at"]) for r in rows}


# --- who may (SEC-049, SEC-002) -------------------------------------------------------------------


@pytest.mark.redis
@pytest.mark.parametrize("role", ["owner", "editor", "viewer"])
async def test_only_owners_read_and_change_the_settings(panel_app, http, clock, superuser_conn, role) -> None:
    iid, pid = await new_institution(superuser_conn)
    caller = await join(panel_app, http, clock, superuser_conn, iid, role)
    read = await req(http, "GET", f"/{pid}/settings", caller)
    change = await req(http, "PATCH", f"/{pid}/settings", caller, {"conversation_retention_days": 30})
    if role == "owner":
        assert read.status_code == 200
        assert read.json() == {"student_number_format": None, "conversation_retention_days": 90, "max_retention_days": 90}
        assert change.status_code == 200, change.text
        assert await settings_row(superuser_conn, iid) == (None, 30)
    else:
        assert_problem(read, 403)
        assert_problem(change, 403)
        assert await settings_row(superuser_conn, iid) == (None, 90)


@pytest.mark.redis
async def test_another_institution_is_404_and_no_session_is_401(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    assert_problem(await req(http, "GET", f"/{other_pid}/settings", owner), 404)
    assert_problem(await req(http, "PATCH", f"/{other_pid}/settings", owner, {"conversation_retention_days": 1}), 404)
    assert await settings_row(superuser_conn, other_iid) == (None, 90)
    http.cookies.clear()
    assert_problem(await http.get(f"/admin/api/institutions/{pid}/settings"), 401)
    assert_problem(await http.patch(f"/admin/api/institutions/{pid}/settings", json={"conversation_retention_days": 1}, headers=CSRF), 401)


@pytest.mark.redis
async def test_a_change_needs_a_recent_totp_and_a_read_does_not(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    clock.advance(timedelta(minutes=11))
    response = await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": "20######"})
    assert_problem(response, 403)
    assert response.json()["code"] == "step_up_required"
    assert (await req(http, "GET", f"/{pid}/settings", owner)).status_code == 200
    assert await settings_row(superuser_conn, iid) == (None, 90)
    assert (await mfa_post(http, "/step-up", owner.access, {"code": code_now(owner.secret, clock)})).status_code == 204
    assert (await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": "20######"})).status_code == 200
    assert await settings_row(superuser_conn, iid) == ("20######", 90)


# --- what is accepted -----------------------------------------------------------------------------


@pytest.mark.redis
async def test_the_format_is_checked_set_and_cleared(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    for bad in ("12345", "#####", "<script>", "20######" + "#" * 25, "(\\d+)", "20 ######"):
        response = await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": bad})
        assert_problem(response, 422)
        assert response.json()["code"] == "invalid_student_number_format", bad
    assert await settings_row(superuser_conn, iid) == (None, 90)
    response = await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": "  A-######  "})
    assert response.status_code == 200 and response.json()["student_number_format"] == "A-######"
    assert response.json()["conversations_capped"] == 0
    assert (await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": " "})).json()["student_number_format"] is None
    await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": "20######"})
    assert (await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": None})).json()["student_number_format"] is None
    assert await settings_row(superuser_conn, iid) == (None, 90)


@pytest.mark.redis
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"conversation_retention_days": 0},
        {"conversation_retention_days": 91},
        {"conversation_retention_days": "30"},
        {"conversation_retention_days": True},
        {"conversation_retention_days": 30.5},
        {"conversation_retention_days": None},
        {"retention": 30},
        {"student_number_format": 20211234},
    ],
)
async def test_a_bad_body_changes_nothing(panel_app, http, clock, superuser_conn, body) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    response = await req(http, "PATCH", f"/{pid}/settings", owner, body)
    assert response.status_code in (400, 422), response.text
    assert await settings_row(superuser_conn, iid) == (None, 90)
    assert await superuser_conn.fetchval(
        "SELECT count(*) FROM audit_log WHERE institution_id = $1 AND action = 'institution.settings_changed'", iid
    ) == 0


# --- retention (SEC-132) --------------------------------------------------------------------------


@pytest.mark.redis
async def test_a_shorter_period_brings_conversations_forward_and_a_longer_one_extends_none(
    panel_app, http, clock, superuser_conn
) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, _ = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    mine = await seed_content(superuser_conn, iid, "Saklama")
    theirs = await seed_content(superuser_conn, other_iid, "Komşu")
    fresh = await conversation(superuser_conn, iid, mine.bot, clock.now, age=timedelta(hours=1))
    old = await conversation(superuser_conn, iid, mine.bot, clock.now, age=timedelta(days=40), left=timedelta(days=50))
    short = await conversation(superuser_conn, iid, mine.bot, clock.now, age=timedelta(hours=2), left=timedelta(days=5))
    neighbour = await conversation(superuser_conn, other_iid, theirs.bot, clock.now)
    before_neighbour = await expiries(superuser_conn, other_iid)
    before_mine = await expiries(superuser_conn, iid)

    response = await req(http, "PATCH", f"/{pid}/settings", owner, {"conversation_retention_days": 30})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["conversation_retention_days"] == 30
    after = await expiries(superuser_conn, iid)
    assert after[fresh.public_id][1] == fresh.started + timedelta(days=30)
    assert after[old.public_id][1] == old.started + timedelta(days=30)  # already past: the purge takes it
    assert after[short.public_id][1] == clock.now + timedelta(days=5)  # sooner already: untouched
    changed = {p for p in after if after[p] != before_mine[p]}
    assert {fresh.public_id, old.public_id} <= changed and short.public_id not in changed
    assert body["conversations_capped"] == len(changed)
    assert await expiries(superuser_conn, other_iid) == before_neighbour
    assert neighbour.public_id in before_neighbour

    longer = await req(http, "PATCH", f"/{pid}/settings", owner, {"conversation_retention_days": 90})
    assert longer.status_code == 200 and longer.json()["conversations_capped"] == 0
    assert await expiries(superuser_conn, iid) == after


@pytest.mark.redis
async def test_each_change_is_audited_without_the_format(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": "Q7######", "conversation_retention_days": 45})
    await req(http, "PATCH", f"/{pid}/settings", owner, {"conversation_retention_days": 45})  # no change: not recorded
    rows = await superuser_conn.fetch(
        "SELECT actor_id, metadata FROM audit_log WHERE institution_id = $1 AND action = 'institution.settings_changed'", iid
    )
    assert len(rows) == 1 and rows[0]["actor_id"] == owner.public_id
    metadata = json.loads(rows[0]["metadata"]) if isinstance(rows[0]["metadata"], str) else rows[0]["metadata"]
    assert metadata == {
        "student_format_changed": True,
        "student_format_set": True,
        "retention_from": 90,
        "retention_to": 45,
        "conversations_capped": 0,
    }
    assert "Q7" not in json.dumps(metadata)


async def test_the_cap_function_applies_only_the_stored_period_of_the_current_tenant(superuser_conn, clock) -> None:
    """It runs as the schema owner, which RLS binds too: the owner policies must let it see the
    tenant's rows (a definer function without them changes nothing), and only those."""
    iid, _ = await new_institution(superuser_conn)
    other_iid, _ = await new_institution(superuser_conn)
    mine = await seed_content(superuser_conn, iid, "Fonksiyon")
    theirs = await seed_content(superuser_conn, other_iid, "Diger")
    long = await conversation(superuser_conn, iid, mine.bot, clock.now, age=timedelta(days=2))
    await conversation(superuser_conn, other_iid, theirs.bot, clock.now, age=timedelta(days=2))
    await superuser_conn.execute("UPDATE institutions SET conversation_retention_days = 1 WHERE id = ANY($1::uuid[])", [iid, other_iid])
    before_other = await expiries(superuser_conn, other_iid)
    # No app.institution_id: no tenant, no row.
    assert await superuser_conn.fetchval("SELECT cap_conversation_retention()") == 0
    async with superuser_conn.transaction():
        await superuser_conn.execute("SELECT set_config('app.institution_id', $1, true)", str(iid))
        capped = await superuser_conn.fetchval("SELECT cap_conversation_retention()")
        again = await superuser_conn.fetchval("SELECT cap_conversation_retention()")
    after = await expiries(superuser_conn, iid)
    assert capped >= 1 and again == 0  # it only lowers: a second run finds nothing longer
    assert after[long.public_id][1] == long.started + timedelta(days=1)
    assert all(expires <= started + timedelta(days=1) for started, expires in after.values())
    assert await expiries(superuser_conn, other_iid) == before_other


async def test_the_cap_function_takes_no_period_from_its_caller(superuser_conn) -> None:
    signature = await superuser_conn.fetchval(
        "SELECT pg_get_function_identity_arguments(oid) FROM pg_proc WHERE proname = 'cap_conversation_retention'"
    )
    assert signature == ""
    granted = await superuser_conn.fetchval(
        "SELECT has_function_privilege('justbot_app', 'cap_conversation_retention()', 'EXECUTE')"
    )
    assert granted is True
    assert await superuser_conn.fetchval("SELECT has_function_privilege('public', 'cap_conversation_retention()', 'EXECUTE')") is False


@pytest.mark.redis
async def test_a_new_widget_conversation_lives_as_long_as_the_period(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, _, _, token, _ = await chat_setup(panel_app, http, clock, superuser_conn, redis_client)
    await superuser_conn.execute("UPDATE institutions SET conversation_retention_days = 7 WHERE id = $1", iid)
    response = await ask(http, panel_app, token)
    assert response.status_code == 200, response.text
    meta = events(response)[0][1]
    row = await superuser_conn.fetchrow("SELECT started_at, expires_at FROM conversations WHERE public_id = $1", meta["conversation_id"])
    assert row["expires_at"] - row["started_at"] == timedelta(days=7)


@pytest.mark.redis
async def test_a_period_shortened_while_a_question_is_prepared_still_binds_its_new_conversation(
    panel_app, http, clock, superuser_conn, redis_client, monkeypatch
) -> None:
    """The period is read when the conversation is stored, not when the question was checked: a
    shorter period saved in between applies to it (the cap only sees rows that already exist)."""
    iid, _, _, token, _ = await chat_setup(panel_app, http, clock, superuser_conn, redis_client)
    chat = panel_app.state.chat
    real = chat.prepare

    async def prepare_then_shorten(*args, **kwargs):
        prepared = await real(*args, **kwargs)
        await superuser_conn.execute("UPDATE institutions SET conversation_retention_days = 3 WHERE id = $1", iid)
        return prepared

    monkeypatch.setattr(chat, "prepare", prepare_then_shorten)
    response = await ask(http, panel_app, token)
    assert response.status_code == 200, response.text
    meta = events(response)[0][1]
    row = await superuser_conn.fetchrow("SELECT started_at, expires_at FROM conversations WHERE public_id = $1", meta["conversation_id"])
    assert row["expires_at"] - row["started_at"] == timedelta(days=3)


# --- the format reaches the guards (SEC-030) ------------------------------------------------------


@pytest.mark.redis
async def test_the_format_set_here_reaches_input_masking_and_the_output_guard(
    panel_app, http, clock, superuser_conn, redis_client, monkeypatch
) -> None:
    iid, pid, owner, content, _ = await console_setup(panel_app, http, clock, superuser_conn, redis_client, role="owner")
    seen = []
    real = orchestrator_module.AnswerVerifier

    def spy(*args, **kwargs):
        seen.append(kwargs.get("student_format"))
        return real(*args, **kwargs)

    monkeypatch.setattr(orchestrator_module, "AnswerVerifier", spy)
    question = {"question": f"Öğrenci no {STUDENT}, harç ne kadar?"}
    before = await req(http, "POST", console_path(pid, content.bot_public), owner, question)
    assert before.status_code == 200 and before.json()["pii_masked"] is False
    assert (await req(http, "PATCH", f"/{pid}/settings", owner, {"student_number_format": "20######"})).status_code == 200
    after = await req(http, "POST", console_path(pid, content.bot_public), owner, question)
    assert after.status_code == 200 and after.json()["pii_masked"] is True
    assert seen[0] is None and seen[-1] is not None and seen[-1].fullmatch(STUDENT)
