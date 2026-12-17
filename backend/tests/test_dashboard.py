# covers: SEC-002, SEC-031, SEC-049, SEC-063, API-006, API-060
"""The panel's dashboard (Spec 05 section 6.1, #112): every member reads the institution's last
7 or 30 local days; expired conversations and other institutions are not counted, document titles
are masked, and the budget comes from the quota ledger (left out when Redis cannot answer)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.services.chat.dashboard import DashboardService, Prices
from app.services.limits.base import LimiterUnavailable
from tests.content_seed import seed_content
from tests.test_conversations import Seeded, conversation, message, problem, setup
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]

TCKN = "10000000146"
EMAIL = "ali.veli@ornek.edu.tr"
# The frozen clock is 2026-12-07 09:00 UTC = 12:00 in Istanbul: the 7-day window starts on
# 2026-12-01 at local midnight, 2026-11-30 21:00 UTC.
WINDOW_START = datetime(2026, 11, 30, 21, 0, tzinfo=UTC)


def base(pid: str, days: int | None = None) -> str:
    return f"/{pid}/dashboard" + ("" if days is None else f"?days={days}")


async def trace(conn, iid, bot, message_public: str, *, tokens_in: int, tokens_out: int, cost: int, cache_hit: bool) -> None:
    await conn.execute(
        "INSERT INTO query_traces (id, message_id, institution_id, bot_id, pipeline_j, tokens_in, tokens_out, cost_micro_usd,"
        " cache_hit) SELECT $1, id, institution_id, bot_id, 'j2', $3, $4, $5, $6 FROM messages WHERE public_id = $2",
        uuid.uuid4(), message_public, tokens_in, tokens_out, cost, cache_hit,
    )


def cites(*titles: str) -> list[dict]:
    return [{"id": f"c{n}", "title": t, "snippet": "..."} for n, t in enumerate(titles, 1)]


async def at(conn, iid, bot, started: datetime, now: datetime, *, left: timedelta = timedelta(days=90)) -> Seeded:
    return await conversation(conn, iid, bot, now, age=now - started, left=left)


async def seed_window(conn, iid, content, now: datetime) -> None:
    bot = content.bot
    today = await conversation(conn, iid, bot, now)
    await message(conn, iid, bot, today, "user", "Harç ne kadar?")
    answered = await message(
        conn, iid, bot, today, "assistant", "1500 TL.", rating="up",
        citations=cites("Yönetmelik A", "Yönetmelik A", "Yönerge B"),
    )
    await message(conn, iid, bot, today, "user", "Yurt?")
    refused = await message(conn, iid, bot, today, "assistant", "Bilmiyorum.", refusal="low_relevance", rating="down")
    await message(conn, iid, bot, today, "user", "Burs?")
    await message(conn, iid, bot, today, "assistant", "", refusal="interrupted")
    # The budget was used up: search results were given. Not a refusal by the bot either.
    await message(conn, iid, bot, today, "assistant", "Arama sonuçları", refusal="search_only")
    await trace(conn, iid, bot, answered, tokens_in=100, tokens_out=20, cost=50, cache_hit=True)
    await trace(conn, iid, bot, refused, tokens_in=10, tokens_out=0, cost=5, cache_hit=False)

    earlier = await conversation(conn, iid, bot, now, age=timedelta(days=3))
    await message(conn, iid, bot, earlier, "user", "Staj?")
    await message(conn, iid, bot, earlier, "assistant", "20 iş günü.", citations=[*cites("Yönetmelik A"), 7, None, "Yönerge B", {"title": 7}, {"title": None}])

    # The first local second of the window counts; the second before it does not.
    first = await at(conn, iid, bot, WINDOW_START, now)
    await message(conn, iid, bot, first, "user", "Mezuniyet?", offset_s=0)
    before = await at(conn, iid, bot, WINDOW_START - timedelta(seconds=1), now)
    await message(conn, iid, bot, before, "user", "Kayıt?", offset_s=0)

    older = await conversation(conn, iid, bot, now, age=timedelta(days=10))
    await message(conn, iid, bot, older, "user", "Ders?")
    await message(conn, iid, bot, older, "assistant", "Seçmeli.", citations=cites("Yönerge B"), rating="down")

    # Expired: waiting for the retention purge, so not counted.
    expired = await conversation(conn, iid, bot, now, age=timedelta(hours=2), left=timedelta(hours=-1))
    await message(conn, iid, bot, expired, "user", "Gizli?")
    gone = await message(conn, iid, bot, expired, "assistant", "Evet.", rating="up", citations=cites("Silinecek"))
    await trace(conn, iid, bot, gone, tokens_in=999, tokens_out=999, cost=999, cache_hit=True)


async def test_the_last_seven_days_are_counted_per_local_day(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    await seed_window(superuser_conn, iid, content, clock.now)
    # Another institution's activity is never counted.
    other_iid, _ = await new_institution(superuser_conn)
    other = await seed_content(superuser_conn, other_iid, "Baska")
    foreign = await conversation(superuser_conn, other_iid, other.bot, clock.now)
    await message(superuser_conn, other_iid, other.bot, foreign, "user", "Baska?")

    response = await req(http, "GET", base(pid), viewer)
    assert response.status_code == 200, response.text
    body = response.json()
    budget = body.pop("budget")
    daily = body.pop("daily")
    assert body == {
        "days": 7,
        "first_day": "2026-12-01",
        "last_day": "2026-12-07",
        "questions": 5,
        "answered": 2,
        "refused": 1,
        "interrupted": 1,
        "search_only": 1,
        "thumbs_up": 1,
        "thumbs_down": 1,
        "traced": 2,
        "cache_hits": 1,
        "tokens_in": 110,
        "tokens_out": 20,
        "cost_micro_usd": None,  # no price is set in the test settings
        "top_documents": [
            {"bot_id": content.bot_public, "bot_name": "Sohbet bot", "title": "Yönetmelik A", "answers": 2},
            {"bot_id": content.bot_public, "bot_name": "Sohbet bot", "title": "Yönerge B", "answers": 1},
        ],
    }
    assert [d["day"] for d in daily] == [f"2026-12-0{n}" for n in range(1, 8)]
    counts = {d["day"]: (d["questions"], d["answered"], d["refused"]) for d in daily}
    assert counts["2026-12-07"] == (3, 1, 1)
    assert counts["2026-12-04"] == (1, 1, 0)
    assert counts["2026-12-01"] == (1, 0, 0)
    assert sum(q for q, _, _ in counts.values()) == 5
    assert budget == {"period": "2026-12", "used": 0, "reserved": 0, "limit": panel_app.state.settings.quota_institution_monthly_tokens}
    assert "Silinecek" not in response.text


async def test_the_thirty_day_window_reaches_further_back(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    await seed_window(superuser_conn, iid, content, clock.now)
    response = await req(http, "GET", base(pid, 30), viewer)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["days"], body["first_day"], body["last_day"]) == (30, "2026-11-08", "2026-12-07")
    assert (body["questions"], body["answered"], body["refused"]) == (7, 3, 1)
    assert (body["thumbs_up"], body["thumbs_down"]) == (1, 2)
    assert len(body["daily"]) == 30
    assert [(d["title"], d["answers"]) for d in body["top_documents"]] == [("Yönerge B", 2), ("Yönetmelik A", 2)]


async def test_an_empty_institution_has_zero_days(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    body = (await req(http, "GET", base(pid), viewer)).json()
    assert body["questions"] == body["traced"] == body["tokens_in"] == 0 and body["cost_micro_usd"] is None
    assert body["top_documents"] == []
    assert all(d["questions"] == 0 for d in body["daily"]) and len(body["daily"]) == 7


async def test_the_budget_is_what_the_month_billed_on_the_ledger(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    await superuser_conn.execute("UPDATE institutions SET monthly_token_budget = 5000 WHERE id = $1", iid)
    billed, booked = f"quota:billed:institution:{iid}:2026-12", f"quota:institution:{iid}:2026-12"
    # A reservation still running is booked but not billed: only billed tokens fill the gauge.
    await redis_client.set(billed, 1234)
    await redis_client.set(booked, 4000)
    await redis_client.set(f"quota:billed:institution:{iid}:2026-11", 9999)
    try:
        body = (await req(http, "GET", base(pid), viewer)).json()
    finally:
        await redis_client.delete(billed, booked, f"quota:billed:institution:{iid}:2026-11")
    # The gate counts what is booked; the panel shows both, so "used up" can follow the gate.
    assert body["budget"] == {"period": "2026-12", "used": 1234, "reserved": 4000, "limit": 5000}


class _NoRedis:
    async def usage(self, budget) -> tuple[int, int]:
        raise LimiterUnavailable


async def test_without_redis_the_budget_is_left_out_and_the_rest_answers(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    await seed_window(superuser_conn, iid, content, clock.now)
    real = panel_app.state.dashboard
    panel_app.state.dashboard = DashboardService(panel_app.state.db, _NoRedis(), real._quota, Prices(), clock)  # type: ignore[arg-type]
    try:
        response = await req(http, "GET", base(pid), viewer)
    finally:
        panel_app.state.dashboard = real
    assert response.status_code == 200, response.text
    assert response.json()["budget"] is None
    assert response.json()["questions"] == 5


async def test_document_titles_are_masked_on_the_way_out(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    c = await conversation(superuser_conn, iid, content.bot, clock.now)
    await message(superuser_conn, iid, content.bot, c, "user", "Soru")
    await message(superuser_conn, iid, content.bot, c, "assistant", "Cevap", citations=cites(f"Liste {TCKN} {EMAIL}"))
    response = await req(http, "GET", base(pid), viewer)
    assert response.status_code == 200, response.text
    assert TCKN not in response.text and EMAIL not in response.text
    [doc] = response.json()["top_documents"]
    assert doc["answers"] == 1 and doc["title"].startswith("Liste ")


@pytest.mark.parametrize("days", ["14", "0", "-7", "seven", "7.0"])
async def test_only_the_seven_and_thirty_day_windows_exist(panel_app, http, clock, superuser_conn, days) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    response = await req(http, "GET", f"/{pid}/dashboard?days={days}", viewer)
    assert response.status_code == 422


async def test_every_role_reads_it_and_no_one_else(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    for role in ("editor", "owner"):
        member = await join(panel_app, http, clock, superuser_conn, iid, role)
        assert (await req(http, "GET", base(pid), member)).status_code == 200
    other_iid, other_pid = await new_institution(superuser_conn)
    outsider = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    problem(await req(http, "GET", base(pid), outsider), 404, "not_found")
    http.cookies.clear()
    response = await http.get(f"/admin/api/institutions/{pid}/dashboard", headers=CSRF)
    assert_problem(response, 401)


async def test_the_cost_is_the_tokens_at_the_set_price(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    await seed_window(superuser_conn, iid, content, clock.now)
    real = panel_app.state.dashboard
    # 110 in at 100 000 µ$/Mtok + 20 out at 400 000 µ$/Mtok = 11 + 8 = 19 µ$ (the traces' own column is not read).
    panel_app.state.dashboard = DashboardService(panel_app.state.db, real._ledger, real._quota, Prices(100_000, 400_000), clock)
    try:
        body = (await req(http, "GET", base(pid), viewer)).json()
    finally:
        panel_app.state.dashboard = real
    assert (body["tokens_in"], body["tokens_out"], body["cost_micro_usd"]) == (110, 20, 19)


async def test_the_same_title_in_two_bots_is_two_rows(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    other = await seed_content(superuser_conn, iid, "Kutuphane")
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", other.conversation)
    for bot, n in ((content.bot, 2), (other.bot, 1)):
        for _ in range(n):
            c = await conversation(superuser_conn, iid, bot, clock.now)
            await message(superuser_conn, iid, bot, c, "user", "Soru")
            await message(superuser_conn, iid, bot, c, "assistant", "Cevap", citations=cites("Yönetmelik"))
    body = (await req(http, "GET", base(pid), viewer)).json()
    assert [(d["bot_id"], d["title"], d["answers"]) for d in body["top_documents"]] == [
        (content.bot_public, "Yönetmelik", 2),
        (other.bot_public, "Yönetmelik", 1),
    ]
