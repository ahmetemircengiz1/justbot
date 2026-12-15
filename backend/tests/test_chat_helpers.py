"""The chat's helper calls (#96): feedback, the asker's own deletion, a citation's detail."""

# covers: RAG-140, SEC-002, SEC-030, SEC-031, SEC-062

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.test_chat_messages import ask, events, setup
from tests.test_platform_invites import gate_open  # noqa: F401  (fixture)
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)
from tests.test_widget_sessions import chat_origin, human, open_session

pytestmark = pytest.mark.db


def headers(panel_app, token: str | None, origin: str | None = "chat") -> dict[str, str]:
    out = {}
    if token is not None:
        out["Authorization"] = f"Bearer {token}"
    if origin:
        out["Origin"] = chat_origin(panel_app) if origin == "chat" else origin
    return out


async def answered(panel_app, http, clock, superuser_conn, redis_client):
    iid, bot, _, token, created = await setup(panel_app, http, clock, superuser_conn, redis_client)
    got = events(await ask(http, panel_app, token))
    meta, citations = got[0][1], dict(got)["citations"]
    return iid, token, created, meta, citations


async def stranger(panel_app, http, redis_client, created) -> str:
    """Another subject's session on the same widget."""
    human(panel_app, redis_client, "other")
    response = await open_session(http, panel_app, created["key"], token="other", subject="o" * 22)
    return response.json()["session_token"]


async def feedback(http, panel_app, token, origin="chat", **body):
    return await http.post("/v1/chat/feedback", json=body, headers=headers(panel_app, token, origin))


OWN_FEEDBACK = "SELECT f.* FROM feedback f JOIN messages m ON m.id = f.message_id WHERE m.public_id = $1"


def assert_problem(response, status: int) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")


# --- feedback ------------------------------------------------------------------------------------


async def test_feedback_is_stored_once_per_answer_and_can_change(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, token, _, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    assert (await feedback(http, panel_app, token, message_id=meta["message_id"], rating="up")).status_code == 204
    response = await feedback(
        http, panel_app, token, message_id=meta["message_id"], rating="down", reason_code="outdated",
        comment="Beni 0532 123 45 67 numaradan arayın",
    )
    assert response.status_code == 204, response.text
    rows = await superuser_conn.fetch(OWN_FEEDBACK, meta["message_id"])
    assert len(rows) == 1 and rows[0]["rating"] == "down" and rows[0]["reason_code"] == "outdated"
    assert "123 45 67" not in rows[0]["comment_masked"] and rows[0]["comment_masked"].startswith("Beni ")


async def test_feedback_reaches_only_the_sessions_own_answers(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, token, created, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    other = await stranger(panel_app, http, redis_client, created)
    assert_problem(await feedback(http, panel_app, other, message_id=meta["message_id"], rating="up"), 404)
    question = await superuser_conn.fetchval(
        "SELECT m.public_id FROM messages m JOIN conversations c ON c.id = m.conversation_id"
        " WHERE c.public_id = $1 AND m.role = 'user'", meta["conversation_id"],
    )
    assert_problem(await feedback(http, panel_app, token, message_id=question, rating="up"), 404)  # a question
    assert_problem(await feedback(http, panel_app, token, message_id="msg_" + "Q" * 22, rating="up"), 404)
    assert_problem(await feedback(http, panel_app, token, message_id="nonsense", rating="up"), 404)
    assert await superuser_conn.fetch(OWN_FEEDBACK, meta["message_id"]) == []


async def test_a_reason_and_a_comment_go_with_a_down_only(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    mid = meta["message_id"]
    assert_problem(await feedback(http, panel_app, token, message_id=mid, rating="up", reason_code="wrong"), 400)
    assert_problem(await feedback(http, panel_app, token, message_id=mid, rating="up", comment="iyi"), 400)
    for bad in (
        {"rating": "meh"},
        {"rating": "down", "reason_code": "boring"},
        {"rating": "down", "comment": "x" * 501},
        {"rating": "down", "extra": 1},
    ):
        response = await feedback(http, panel_app, token, message_id=mid, **bad)
        assert response.status_code in (400, 422), bad


async def test_a_comment_is_cut_to_its_limit_after_masking(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, token, _, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    comment = "a@b.co " * 71 + "x"  # 498 chars; masked e-mails grow past the column's limit
    assert len(comment) <= 500
    response = await feedback(http, panel_app, token, message_id=meta["message_id"], rating="down", comment=comment)
    assert response.status_code == 204, response.text
    stored = (await superuser_conn.fetch(OWN_FEEDBACK, meta["message_id"]))[0]["comment_masked"]
    assert len(stored) <= 500 and "a@b.co" not in stored


# --- deletion ------------------------------------------------------------------------------------


async def test_the_asker_deletes_a_conversation_and_everything_below_it(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, token, created, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    await feedback(http, panel_app, token, message_id=meta["message_id"], rating="up")
    other = await stranger(panel_app, http, redis_client, created)
    path = f"/v1/chat/conversations/{meta['conversation_id']}"
    cid = await superuser_conn.fetchval("SELECT id FROM conversations WHERE public_id = $1", meta["conversation_id"])
    mids = [r["id"] for r in await superuser_conn.fetch("SELECT id FROM messages WHERE conversation_id = $1", cid)]
    counts = (
        "SELECT (SELECT count(*) FROM conversations WHERE id = $1), (SELECT count(*) FROM messages WHERE id = ANY($2)),"
        " (SELECT count(*) FROM query_traces WHERE message_id = ANY($2)), (SELECT count(*) FROM feedback WHERE message_id = ANY($2))"
    )
    assert tuple(await superuser_conn.fetchrow(counts, cid, mids)) == (1, 2, 1, 1)
    assert_problem(await http.delete(path, headers=headers(panel_app, other)), 404)  # not theirs
    assert tuple(await superuser_conn.fetchrow(counts, cid, mids)) == (1, 2, 1, 1)
    assert (await http.delete(path, headers=headers(panel_app, token))).status_code == 204
    assert tuple(await superuser_conn.fetchrow(counts, cid, mids)) == (0, 0, 0, 0)
    assert_problem(await http.delete(path, headers=headers(panel_app, token)), 404)  # once
    assert_problem(await http.delete("/v1/chat/conversations/nonsense", headers=headers(panel_app, token)), 404)


async def test_an_expired_conversation_is_out_of_reach(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, meta, citations = await answered(panel_app, http, clock, superuser_conn, redis_client)
    await superuser_conn.execute(
        "UPDATE conversations SET started_at = $2::timestamptz - interval '90 days', expires_at = $2::timestamptz WHERE public_id = $1",
        meta["conversation_id"], clock(),  # it expired just now, by the frozen clock
    )
    assert_problem(await feedback(http, panel_app, token, message_id=meta["message_id"], rating="up"), 404)
    assert_problem(await http.get(f"/v1/chat/sources/{citations[0]['citation_id']}", headers=headers(panel_app, token)), 404)


# --- citation detail -----------------------------------------------------------------------------


async def test_a_citations_detail_is_the_stored_one(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, created, meta, citations = await answered(panel_app, http, clock, superuser_conn, redis_client)
    cited = citations[0]
    assert cited["citation_id"] == f"{meta['message_id']}.1"
    response = await http.get(f"/v1/chat/sources/{cited['citation_id']}", headers=headers(panel_app, token))
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    detail = response.json()
    assert detail["id"] == cited["citation_id"] and detail["title"] == cited["title"]
    assert detail["snippet"] and len(detail["snippet"]) <= 1000
    assert set(detail) == {"id", "title", "article_no", "page", "date", "url", "snippet"}
    other = await stranger(panel_app, http, redis_client, created)
    assert_problem(await http.get(f"/v1/chat/sources/{cited['citation_id']}", headers=headers(panel_app, other)), 404)
    for bad in (f"{meta['message_id']}.9", f"{meta['message_id']}.0", "S1", f"{meta['message_id']}"):
        assert_problem(await http.get(f"/v1/chat/sources/{bad}", headers=headers(panel_app, token)), 404)


async def test_a_long_stored_snippet_is_cut_to_a_thousand(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, meta, citations = await answered(panel_app, http, clock, superuser_conn, redis_client)
    await superuser_conn.execute(
        "UPDATE messages SET citations = jsonb_set(citations, '{0,snippet}', to_jsonb(repeat('y', 3000))) WHERE public_id = $1",
        meta["message_id"],
    )
    detail = (await http.get(f"/v1/chat/sources/{citations[0]['citation_id']}", headers=headers(panel_app, token))).json()
    assert detail["snippet"] == "y" * 1000


# --- the gate ------------------------------------------------------------------------------------


async def test_every_helper_needs_the_session_and_the_chat_origin(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, meta, citations = await answered(panel_app, http, clock, superuser_conn, redis_client)
    calls = [
        lambda h: http.post("/v1/chat/feedback", json={"message_id": meta["message_id"], "rating": "up"}, headers=h),
        lambda h: http.delete(f"/v1/chat/conversations/{meta['conversation_id']}", headers=h),
        lambda h: http.get(f"/v1/chat/sources/{citations[0]['citation_id']}", headers=h),
    ]
    for call in calls:
        assert_problem(await call(headers(panel_app, None)), 401)
        assert_problem(await call(headers(panel_app, "not-a-token")), 401)
        assert (await call(headers(panel_app, token, origin="https://evil.example"))).status_code == 403
        assert (await call(headers(panel_app, token, origin=None))).status_code == 403


async def test_helper_calls_are_counted_before_any_lookup_in_their_own_bucket(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, _, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    helpers = panel_app.state.chat_helpers
    helpers._rates = replace(helpers._rates, session_per_minute=1)  # the question above used the questions' one
    for _ in range(3):  # helper calls have three times the room, apart from the questions
        assert_problem(await http.get("/v1/chat/sources/S1", headers=headers(panel_app, token)), 404)
    assert_problem(await http.get("/v1/chat/sources/S1", headers=headers(panel_app, token)), 429)


async def test_another_institutions_session_reaches_nothing(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, token, _, meta, citations = await answered(panel_app, http, clock, superuser_conn, redis_client)
    # A second institution's widget and session on the same platform.
    _, _, _, foreign, _ = await setup(panel_app, http, clock, superuser_conn, redis_client)
    assert_problem(await feedback(http, panel_app, foreign, message_id=meta["message_id"], rating="up"), 404)
    assert_problem(await http.get(f"/v1/chat/sources/{citations[0]['citation_id']}", headers=headers(panel_app, foreign)), 404)
    assert_problem(
        await http.delete(f"/v1/chat/conversations/{meta['conversation_id']}", headers=headers(panel_app, foreign)), 404
    )
    assert await superuser_conn.fetchval("SELECT count(*) FROM conversations WHERE public_id = $1", meta["conversation_id"]) == 1


async def test_each_citation_id_names_its_own_place(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    await superuser_conn.execute(
        "UPDATE messages SET citations = jsonb_build_array("
        " jsonb_build_object('id', 'S1', 'title', 'Birinci', 'snippet', 'bir'),"
        " jsonb_build_object('id', 'S2', 'title', 'İkinci', 'snippet', 'iki')) WHERE public_id = $1",
        meta["message_id"],
    )
    for n, title in ((1, "Birinci"), (2, "İkinci")):
        detail = (await http.get(f"/v1/chat/sources/{meta['message_id']}.{n}", headers=headers(panel_app, token))).json()
        assert detail["title"] == title


# --- review round 1 ------------------------------------------------------------------------------


async def test_a_conversation_still_answering_is_not_deleted(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    cid = await superuser_conn.fetchval("SELECT id FROM conversations WHERE public_id = $1", meta["conversation_id"])
    await redis_client.set(f"rag:conv:{cid}", "streaming", px=60_000)  # an answer is being written
    path = f"/v1/chat/conversations/{meta['conversation_id']}"
    assert_problem(await http.delete(path, headers=headers(panel_app, token)), 409)
    assert await superuser_conn.fetchval("SELECT count(*) FROM conversations WHERE id = $1", cid) == 1
    await redis_client.delete(f"rag:conv:{cid}")
    assert (await http.delete(path, headers=headers(panel_app, token))).status_code == 204


async def test_an_expired_conversation_can_still_be_deleted(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    await superuser_conn.execute(
        "UPDATE conversations SET started_at = $2::timestamptz - interval '90 days', expires_at = $2::timestamptz WHERE public_id = $1",
        meta["conversation_id"], clock(),
    )
    path = f"/v1/chat/conversations/{meta['conversation_id']}"
    assert (await http.delete(path, headers=headers(panel_app, token))).status_code == 204
    assert await superuser_conn.fetchval("SELECT count(*) FROM conversations WHERE public_id = $1", meta["conversation_id"]) == 0


# --- review round 2 ------------------------------------------------------------------------------


async def test_a_question_to_a_conversation_deleted_meanwhile_is_a_404(panel_app, http, clock, superuser_conn, redis_client) -> None:
    from tests.test_chat_messages import QUESTION

    _, token, _, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    service = panel_app.state.chat
    question = await service.prepare(  # checked while the conversation was there
        token, request_origin=chat_origin(panel_app), ip="198.51.100.20", message=QUESTION,
        bot_id=None, conversation_id=meta["conversation_id"], language=None,
    )
    path = f"/v1/chat/conversations/{meta['conversation_id']}"
    assert (await http.delete(path, headers=headers(panel_app, token))).status_code == 204
    got = [(e.name, e.data) async for e in service.answer(question)]
    assert got == [("error", {"code": "not_found", "status": 404})]
    remaining = events(await ask(http, panel_app, token))[-1][1]["usage"]["remaining"]
    assert remaining == 8  # the refused question was given back: only the two asked count


# --- review round 3 ------------------------------------------------------------------------------


async def test_helpers_leave_the_questions_room_alone(panel_app, http, clock, superuser_conn, redis_client) -> None:
    from tests.test_chat_messages import QUESTION

    _, token, _, meta, citations = await answered(panel_app, http, clock, superuser_conn, redis_client)
    for _ in range(12):  # more than the questions' 10 a minute
        response = await http.get(f"/v1/chat/sources/{citations[0]['citation_id']}", headers=headers(panel_app, token))
        assert response.status_code == 200
    got = events(await ask(http, panel_app, token, QUESTION, conversation_id=meta["conversation_id"]))
    assert got[-1][0] == "done"


async def test_feedback_racing_a_deletion_is_a_404(panel_app, http, clock, superuser_conn, redis_client) -> None:
    _, token, _, meta, _ = await answered(panel_app, http, clock, superuser_conn, redis_client)
    helpers = panel_app.state.chat_helpers
    original = helpers._answer

    async def then_deleted(s, claims, message_public):
        row = await original(s, claims, message_public)
        await superuser_conn.execute("DELETE FROM conversations WHERE public_id = $1", meta["conversation_id"])
        return row

    helpers._answer = then_deleted
    assert_problem(await feedback(http, panel_app, token, message_id=meta["message_id"], rating="up"), 404)


# --- review round 4 ------------------------------------------------------------------------------


@pytest.mark.parametrize("tier", ["widget_per_minute", "ip_per_minute"])
async def test_helpers_have_their_own_widget_and_ip_room(panel_app, http, clock, superuser_conn, redis_client, tier) -> None:
    from tests.test_chat_messages import QUESTION

    _, token, _, meta, citations = await answered(panel_app, http, clock, superuser_conn, redis_client)
    chat, helpers = panel_app.state.chat, panel_app.state.chat_helpers
    chat._rules = replace(chat._rules, rates=replace(chat._rules.rates, **{tier: 2}))  # questions: 1 used, 1 left
    helpers._rates = replace(helpers._rates, **{tier: 2})
    for _ in range(6):  # three times the room, counted apart
        response = await http.get(f"/v1/chat/sources/{citations[0]['citation_id']}", headers=headers(panel_app, token))
        assert response.status_code == 200, response.text
    assert_problem(await http.get(f"/v1/chat/sources/{citations[0]['citation_id']}", headers=headers(panel_app, token)), 429)
    got = events(await ask(http, panel_app, token, QUESTION, conversation_id=meta["conversation_id"]))
    assert got[-1][0] == "done"  # the questions' own room is untouched
