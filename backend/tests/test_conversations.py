# covers: SEC-002, SEC-030, SEC-031, SEC-049, API-006, API-060
"""The panel's conversation browser (Spec 05 section 6.1, #111): every member reads the
institution's conversations, masked, filtered by thumbs-down answers and refusals; another
institution's conversation is 404, an expired one is gone, and no response carries unmasked text."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest

from tests.content_seed import public, seed_content, sha
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db]

TCKN = "10000000146"
EMAIL = "ali.veli@ornek.edu.tr"
STUDENT = "21065012"
RAW = f"Numaram {TCKN}, e-postam {EMAIL}, öğrenci no {STUDENT}"


@dataclass
class Seeded:
    id: uuid.UUID
    public_id: str
    started: datetime
    messages: list[str] = field(default_factory=list)


async def conversation(
    conn,
    iid: uuid.UUID,
    bot: uuid.UUID,
    now: datetime,
    *,
    age: timedelta = timedelta(hours=1),
    left: timedelta = timedelta(days=90),
    widget: uuid.UUID | None = None,
) -> Seeded:
    """Times follow the app's frozen clock, not the database's: expiry is judged by the app."""
    cid, pid = uuid.uuid4(), public("cnv")
    started = now - age
    await conn.execute(
        "INSERT INTO conversations (id, public_id, institution_id, bot_id, widget_id, channel, anon_subject_hash, started_at,"
        " last_activity_at, expires_at) VALUES ($1, $2, $3, $4, $5, 'widget', $6, $7, $7, $8)",
        cid, pid, iid, bot, widget, sha(pid), started, now + left,
    )
    return Seeded(cid, pid, started)


async def message(
    conn,
    iid: uuid.UUID,
    bot: uuid.UUID,
    c: Seeded,
    role: str,
    text: str,
    *,
    refusal: str | None = None,
    citations: list | None = None,
    rating: str | None = None,
    comment: str | None = None,
    offset_s: int | None = None,
) -> str:
    mid, pid = uuid.uuid4(), public("msg")
    offset = len(c.messages) if offset_s is None else offset_s
    await conn.execute(
        "INSERT INTO messages (id, public_id, conversation_id, institution_id, bot_id, role, text_masked, citations, refusal_reason,"
        " created_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9, $10)",
        mid, pid, c.id, iid, bot, role, text, json.dumps(citations or []), refusal, c.started + timedelta(seconds=offset),
    )
    if rating is not None:
        await conn.execute(
            "INSERT INTO feedback (message_id, institution_id, bot_id, rating, reason_code, comment_masked) VALUES ($1, $2, $3, $4, $5, $6)",
            mid, iid, bot, rating, "wrong" if rating == "down" else None, comment,
        )
    c.messages.append(pid)
    return pid


def problem(response, status: int, code: str) -> None:
    assert_problem(response, status)
    assert response.json()["code"] == code


def base(pid: str) -> str:
    return f"/{pid}/conversations"


async def setup(panel_app, http, clock, superuser_conn, role: str = "viewer"):
    iid, pid = await new_institution(superuser_conn)
    member = await join(panel_app, http, clock, superuser_conn, iid, role)
    content = await seed_content(superuser_conn, iid, "Sohbet")
    # The seed's own conversation holds a thumbs-down; it is left out so each test sees only its own.
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", content.conversation)
    return iid, pid, member, content


async def test_a_viewer_lists_conversations_with_counts_and_a_masked_preview(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    c = await conversation(superuser_conn, iid, content.bot, clock.now)
    await message(superuser_conn, iid, content.bot, c, "user", "Harç ne kadar?")
    await message(superuser_conn, iid, content.bot, c, "assistant", "1500 TL.", rating="down")
    await message(superuser_conn, iid, content.bot, c, "user", "Yurt?")
    await message(superuser_conn, iid, content.bot, c, "assistant", "Bilmiyorum.", refusal="low_relevance")
    response = await req(http, "GET", base(pid), viewer)
    assert response.status_code == 200, response.text
    [item] = response.json()["items"]
    assert item == {
        "conversation_id": c.public_id,
        "bot_id": content.bot_public,
        "bot_name": "Sohbet bot",
        "widget_id": None,
        "channel": "widget",
        "language": "tr",
        "started_at": item["started_at"],
        "last_activity_at": item["last_activity_at"],
        "message_count": 4,
        "thumbs_down_count": 1,
        "refusal_count": 1,
        "preview": "Harç ne kadar?",
    }
    assert "anon_subject_hash" not in response.text and sha(c.public_id) not in response.text


async def test_the_filters_keep_thumbs_down_and_refused_conversations(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    other = await seed_content(superuser_conn, iid, "Diger")
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", other.conversation)
    plain = await conversation(superuser_conn, iid, content.bot, clock.now)
    await message(superuser_conn, iid, content.bot, plain, "assistant", "Tamam.", rating="up")
    down = await conversation(superuser_conn, iid, content.bot, clock.now)
    await message(superuser_conn, iid, content.bot, down, "assistant", "Yanlış.", rating="down")
    refused = await conversation(superuser_conn, iid, other.bot, clock.now)
    await message(superuser_conn, iid, other.bot, refused, "assistant", "Kapsam dışı.", refusal="out_of_scope")
    # An answer cut short is no refusal by the bot.
    cut = await conversation(superuser_conn, iid, content.bot, clock.now)
    await message(superuser_conn, iid, content.bot, cut, "assistant", "", refusal="interrupted")

    async def ids(query: str) -> set[str]:
        r = await req(http, "GET", base(pid) + query, viewer)
        assert r.status_code == 200, r.text
        return {i["conversation_id"] for i in r.json()["items"]}

    everything = {plain.public_id, down.public_id, refused.public_id, cut.public_id}
    assert await ids("") == everything
    assert await ids("?feedback=down") == {down.public_id}
    assert await ids("?refused=true") == {refused.public_id}
    assert await ids("?refused=false") == everything
    assert await ids("?feedback=down&refused=true") == set()
    assert await ids(f"?bot_id={other.bot_public}") == {refused.public_id}
    r = await req(http, "GET", base(pid) + f"?bot_id={content.bot_public}&refused=true", viewer)
    assert r.json()["items"] == []
    cut_item = next(i for i in (await req(http, "GET", base(pid), viewer)).json()["items"] if i["conversation_id"] == cut.public_id)
    assert cut_item["refusal_count"] == 0
    for bad in ("?feedback=up", "?refused=maybe", "?order=random", "?limit=0", "?limit=101"):
        assert (await req(http, "GET", base(pid) + bad, viewer)).status_code == 422, bad


async def test_expired_conversations_are_not_shown(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    gone = await conversation(
        superuser_conn, iid, content.bot, clock.now, age=timedelta(days=91), left=-timedelta(seconds=1)
    )
    await message(superuser_conn, iid, content.bot, gone, "user", "Eski soru")
    assert (await req(http, "GET", base(pid), viewer)).json()["items"] == []
    problem(await req(http, "GET", f"{base(pid)}/{gone.public_id}", viewer), 404, "not_found")


async def test_another_institutions_conversation_or_bot_is_not_found(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    theirs = await seed_content(superuser_conn, other_iid, "Yabanci")
    foreign = await superuser_conn.fetchval("SELECT public_id FROM conversations WHERE id = $1", theirs.conversation)
    for path in (f"{base(pid)}/{foreign}", f"{base(pid)}/cnv_{'0' * 22}", f"{base(pid)}/not-an-id"):
        problem(await req(http, "GET", path, viewer), 404, "not_found")
    for query in (f"?bot_id={theirs.bot_public}", "?bot_id=bot_" + "0" * 22, "?bot_id=junk"):
        problem(await req(http, "GET", base(pid) + query, viewer), 404, "not_found")
    # Not a member of the other institution: its whole list is 404.
    problem(await req(http, "GET", base(other_pid), viewer), 404, "not_found")
    assert (await req(http, "GET", base(pid), viewer)).json()["items"] == []


async def test_no_response_carries_unmasked_text(panel_app, http, clock, superuser_conn) -> None:
    """A row kept unmasked (before the student format was set, or by an older masker) is masked
    again on the way out: the list preview, every message, the citations and the comment."""
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    await superuser_conn.execute("UPDATE institutions SET student_number_format = '########' WHERE id = $1", iid)
    c = await conversation(superuser_conn, iid, content.bot, clock.now)
    await message(superuser_conn, iid, content.bot, c, "user", RAW)
    await message(
        superuser_conn, iid, content.bot, c, "assistant", RAW,
        citations=[{"title": RAW, "article_no": EMAIL, "page": 3, "url": "https://ornek.edu.tr/yonetmelik"}],
        rating="down", comment=RAW,
    )
    listing = await req(http, "GET", base(pid), viewer)
    detail = await req(http, "GET", f"{base(pid)}/{c.public_id}", viewer)
    assert listing.status_code == 200 and detail.status_code == 200, detail.text
    for response in (listing, detail):
        for raw in (TCKN, EMAIL, STUDENT):
            assert raw not in response.text
    assert listing.json()["items"][0]["preview"] == "Numaram [TCKN], e-postam [EPOSTA], öğrenci no [OGRENCI_NO]"
    user, answer = detail.json()["messages"]
    assert user["text"] == answer["text"] == "Numaram [TCKN], e-postam [EPOSTA], öğrenci no [OGRENCI_NO]"
    assert answer["citations"] == [
        {"n": 1, "title": user["text"], "article_no": "[EPOSTA]", "page": 3, "url": "https://ornek.edu.tr/yonetmelik"}
    ]
    assert answer["feedback"] == {"rating": "down", "reason_code": "wrong", "comment": user["text"]}


async def test_the_detail_lists_messages_in_order_with_safe_citations(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    c = await conversation(superuser_conn, iid, content.bot, clock.now)
    await message(superuser_conn, iid, content.bot, c, "user", "Soru")
    await message(
        superuser_conn, iid, content.bot, c, "assistant", "Cevap",
        citations=[
            "not an object",
            {"title": "Yönetmelik", "url": "javascript:alert(1)", "page": True},
            {"title": "Yönerge", "url": "HTTPS://ornek.edu.tr/a", "page": 2, "article_no": "5"},
        ],
    )
    response = await req(http, "GET", f"{base(pid)}/{c.public_id}", viewer)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["conversation"]["conversation_id"] == c.public_id and body["next_cursor"] is None
    assert [m["message_id"] for m in body["messages"]] == c.messages
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][0]["citations"] == [] and body["messages"][0]["feedback"] is None
    assert body["messages"][1]["citations"] == [
        {"n": 1, "title": "Yönetmelik", "article_no": None, "page": None, "url": None},
        {"n": 2, "title": "Yönerge", "article_no": "5", "page": 2, "url": "HTTPS://ornek.edu.tr/a"},
    ]


async def test_lists_and_messages_page_with_cursors_bound_to_their_filters(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    seeded = []
    for n in range(5):
        c = await conversation(superuser_conn, iid, content.bot, clock.now, age=timedelta(minutes=10 - n))
        await message(superuser_conn, iid, content.bot, c, "assistant", f"Cevap {n}", rating="down")
        seeded.append(c.public_id)
    seen, cursor = [], None
    while True:
        query = "?order=newest&feedback=down&limit=2" + (f"&cursor={cursor}" if cursor else "")
        body = (await req(http, "GET", base(pid) + query, viewer)).json()
        seen += [i["conversation_id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
        # The cursor names its filters and order: replayed under others it is refused.
        for other in ("?order=newest&limit=2", "?order=oldest&feedback=down&limit=2", f"?order=newest&feedback=down&bot_id={content.bot_public}"):
            problem(await req(http, "GET", base(pid) + other + f"&cursor={cursor}", viewer), 400, "invalid_request")
    assert seen == list(reversed(seeded))

    c = await conversation(superuser_conn, iid, content.bot, clock.now)
    for n in range(5):
        await message(superuser_conn, iid, content.bot, c, "user" if n % 2 == 0 else "assistant", f"m{n}")
    got, cursor = [], None
    while True:
        body = (await req(http, "GET", f"{base(pid)}/{c.public_id}?limit=2" + (f"&cursor={cursor}" if cursor else ""), viewer)).json()
        got += [m["message_id"] for m in body["messages"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
        other = seeded[0]
        problem(await req(http, "GET", f"{base(pid)}/{other}?cursor={cursor}", viewer), 400, "invalid_request")
    assert got == c.messages


async def test_every_role_may_read_and_an_outsider_may_not(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, _, content = await setup(panel_app, http, clock, superuser_conn)
    c = await conversation(superuser_conn, iid, content.bot, clock.now)
    for role in ("owner", "editor", "viewer"):
        member = await join(panel_app, http, clock, superuser_conn, iid, role)
        assert (await req(http, "GET", f"{base(pid)}/{c.public_id}", member)).status_code == 200, role
    other_iid, _ = await new_institution(superuser_conn)
    outsider = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    problem(await req(http, "GET", base(pid), outsider), 404, "not_found")
    http.cookies.clear()  # the client's jar keeps the last login
    problem(await http.get(f"/admin/api/institutions{base(pid)}", headers=CSRF), 401, "unauthorized")
