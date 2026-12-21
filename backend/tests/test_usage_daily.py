# covers: OPS-080, OPS-081, OPS-060, SEC-002, SEC-049, API-006
"""Daily usage per bot (#161): the worker's hourly upsert is idempotent and per local day, skips
an institution another worker holds, mails each month's summary once; the panel reads it per
day and per bot, and never another institution's rows."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from app.db import tenant_session
from app.providers.fakes import FakeMailer
from app.services.chat.dashboard import Prices
from app.services.usage.daily import UsageAggregator, previous_period
from tests.content_seed import seed_content
from tests.test_conversations import conversation, message, setup
from tests.test_dashboard import trace
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]

ZONE = "Europe/Istanbul"
PRICES = Prices(input_per_mtok=1_000_000, output_per_mtok=4_000_000)  # $1 and $4 per million


def aggregator(panel_app, clock, prices: Prices = PRICES, mailer: FakeMailer | None = None) -> UsageAggregator:
    return UsageAggregator(panel_app.state.db, prices, ZONE, clock, mailer)


async def rows(conn, iid) -> dict:
    found = await conn.fetch(
        "SELECT bot_id, day, questions, answered, refused, refused_without_llm, search_only, interrupted, cache_hits,"
        " tokens_in, tokens_out, cost_micro_usd FROM usage_daily WHERE institution_id = $1 ORDER BY day, bot_id",
        iid,
    )
    return {(r["bot_id"], r["day"]): tuple(r)[2:] for r in found}


async def seed(conn, iid, bot, now: datetime) -> None:
    today = await conversation(conn, iid, bot, now)
    await message(conn, iid, bot, today, "user", "Harç?")
    answered = await message(conn, iid, bot, today, "assistant", "1500 TL.")
    await message(conn, iid, bot, today, "user", "Yurt?")
    refused_paid = await message(conn, iid, bot, today, "assistant", "Bilmiyorum.", refusal="model_no_answer")
    await message(conn, iid, bot, today, "user", "Saldırı")
    await message(conn, iid, bot, today, "assistant", "Yapamam.", refusal="input_guard")  # no trace: no LLM
    await message(conn, iid, bot, today, "assistant", "Arama", refusal="search_only")
    await trace(conn, iid, bot, answered, tokens_in=1000, tokens_out=200, cost=0, cache_hit=False)
    await trace(conn, iid, bot, refused_paid, tokens_in=500, tokens_out=10, cost=0, cache_hit=False)
    # Yesterday, local: a cache hit billed nothing.
    yesterday = await conversation(conn, iid, bot, now, age=timedelta(days=1))
    await message(conn, iid, bot, yesterday, "user", "Staj?")
    hit = await message(conn, iid, bot, yesterday, "assistant", "20 gün.")
    await trace(conn, iid, bot, hit, tokens_in=0, tokens_out=0, cost=0, cache_hit=True)
    # Five days ago: outside the recomputed days, never written by this pass.
    old = await conversation(conn, iid, bot, now, age=timedelta(days=5))
    await message(conn, iid, bot, old, "user", "Eski?")


async def test_a_pass_writes_one_row_per_bot_and_local_day_and_is_idempotent(panel_app, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Kullanim")
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", content.conversation)
    await seed(superuser_conn, iid, content.bot, clock.now)
    usage = aggregator(panel_app, clock)

    assert await usage.compute(iid) == 2
    first = await rows(superuser_conn, iid)
    # questions, answered, refused, without LLM, search only, interrupted, hits, in, out, cost
    assert first == {
        (content.bot, date(2026, 12, 6)): (1, 1, 0, 0, 0, 0, 1, 0, 0, 0),
        (content.bot, date(2026, 12, 7)): (3, 1, 2, 1, 1, 0, 0, 1500, 210, 1500 + 840),
    }
    assert await usage.compute(iid) == 2
    assert await rows(superuser_conn, iid) == first  # the same input, the same rows

    later = await conversation(superuser_conn, iid, content.bot, clock.now, age=timedelta(minutes=1))
    await message(superuser_conn, iid, content.bot, later, "user", "Burs?")
    await usage.compute(iid)
    assert (await rows(superuser_conn, iid))[(content.bot, date(2026, 12, 7))][0] == 4


async def test_a_recount_after_the_purge_never_lowers_a_day(panel_app, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Saklama")
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", content.conversation)
    await seed(superuser_conn, iid, content.bot, clock.now)
    usage = aggregator(panel_app, clock)
    await usage.compute(iid)
    before = await rows(superuser_conn, iid)
    # A one-day retention purges yesterday's conversation; today's gets one more question.
    await superuser_conn.execute(
        "DELETE FROM conversations WHERE institution_id = $1 AND started_at < $2", iid, clock.now - timedelta(hours=12)
    )
    later = await conversation(superuser_conn, iid, content.bot, clock.now, age=timedelta(minutes=1))
    await message(superuser_conn, iid, content.bot, later, "user", "Burs?")
    await usage.compute(iid)
    after = await rows(superuser_conn, iid)
    assert after[(content.bot, date(2026, 12, 6))] == before[(content.bot, date(2026, 12, 6))]
    assert after[(content.bot, date(2026, 12, 7))][0] == before[(content.bot, date(2026, 12, 7))][0] + 1
    assert after[(content.bot, date(2026, 12, 7))][-1] == 2340  # the cost follows the kept tokens


async def test_without_a_price_the_cost_is_unknown_never_zero(panel_app, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Fiyatsiz")
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", content.conversation)
    await seed(superuser_conn, iid, content.bot, clock.now)
    await aggregator(panel_app, clock, Prices()).compute(iid)
    assert {r[-1] for r in (await rows(superuser_conn, iid)).values()} == {None}


async def test_an_institution_another_worker_holds_is_skipped(panel_app, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Kilit")
    await seed(superuser_conn, iid, content.bot, clock.now)
    await superuser_conn.execute("SELECT pg_advisory_lock(6002, hashtext($1))", str(iid))
    try:
        assert await aggregator(panel_app, clock).compute(iid) == 0
        assert await rows(superuser_conn, iid) == {}
    finally:
        await superuser_conn.execute("SELECT pg_advisory_unlock(6002, hashtext($1))", str(iid))
    assert await aggregator(panel_app, clock).compute(iid) > 0


async def test_the_pass_covers_every_institution_and_no_tenant_can_list_them(panel_app, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn, status="suspended")
    content = await seed_content(superuser_conn, iid, "Askida")
    await seed(superuser_conn, iid, content.bot, clock.now)
    pending, _ = await new_institution(superuser_conn, status="pending")
    usage = aggregator(panel_app, clock)
    await usage.run_once()
    assert await rows(superuser_conn, iid) != {}
    async with tenant_session(panel_app.state.db, iid) as s:
        from sqlalchemy import text

        assert list((await s.execute(text("SELECT institution_id FROM usage_institutions()"))).scalars()) == []
    assert pending not in [r["institution_id"] for r in await superuser_conn.fetch("SELECT DISTINCT institution_id FROM usage_daily")]


async def test_a_pass_with_a_failed_institution_counts_the_others_and_reports_a_backlog(
    panel_app, clock, superuser_conn, monkeypatch
) -> None:
    good, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, good, "Iyi")
    await seed(superuser_conn, good, content.bot, clock.now)
    bad, _ = await new_institution(superuser_conn)
    usage = aggregator(panel_app, clock)
    real = usage.compute

    async def compute(institution_id):
        if institution_id == bad:
            raise RuntimeError("broken")
        return await real(institution_id)

    monkeypatch.setattr(usage, "compute", compute)
    from app.services.ops.schedule import Partial

    assert isinstance(await usage.run_once(), Partial)
    assert await rows(superuser_conn, good) != {}

    async def broken(institution_id):
        raise RuntimeError("broken")

    monkeypatch.setattr(usage, "compute", broken)
    with pytest.raises(RuntimeError):
        await usage.run_once()  # every institution failed: a failed run


def test_the_previous_period_is_the_month_before() -> None:
    assert previous_period(date(2027, 1, 1)) == ("2026-12", date(2026, 12, 1), date(2026, 12, 31))
    assert previous_period(date(2028, 3, 15)) == ("2028-02", date(2028, 2, 1), date(2028, 2, 29))


async def test_the_owners_get_the_months_summary_once(panel_app, http, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    bot = uuid.uuid4()  # a bot deleted since: its usage still counts
    for day, questions, cost in ((date(2026, 12, 1), 10, 2000), (date(2026, 12, 31), 30, 6000), (date(2027, 1, 1), 99, 99)):
        await superuser_conn.execute(
            "INSERT INTO usage_daily (institution_id, bot_id, day, questions, answered, refused, refused_without_llm,"
            " cache_hits, tokens_in, tokens_out, cost_micro_usd) VALUES ($1, $2, $3, $4, $4, 0, 0, 1, 100, 10, $5)",
            iid, bot, day, questions, cost,
        )
    clock.now = datetime(2027, 1, 3, 10, 0, tzinfo=UTC)
    mailer = FakeMailer()
    usage = aggregator(panel_app, clock, mailer=mailer)
    assert await usage.report(iid) is True
    assert [m.to for m in mailer.outbox] == [owner.email]
    text = mailer.outbox[0].text
    assert "2026-12" in text and "Soru: 40" in text and "$0.01" in text and "Questions: 40" in text
    assert "99" not in text.split("Usage summary")[1].split("\n")[1]
    assert await usage.report(iid) is False  # once a month
    assert len(mailer.outbox) == 1


async def test_the_month_waits_for_its_last_day_and_for_the_lock_and_is_counted_whole(
    panel_app, http, clock, superuser_conn
) -> None:
    iid, _ = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    content = await seed_content(superuser_conn, iid, "Ay")
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", content.conversation)
    # December's questions that no hourly pass counted (the worker was down, or not yet rolled out).
    mid = await conversation(superuser_conn, iid, content.bot, datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    await message(superuser_conn, iid, content.bot, mid, "user", "Harç?")
    await message(superuser_conn, iid, content.bot, mid, "user", "Yurt?")
    mailer = FakeMailer()
    usage = aggregator(panel_app, clock, mailer=mailer)

    clock.now = datetime(2027, 1, 2, 10, 0, tzinfo=UTC)  # 2 January: the 31st may still get traces
    assert await usage.report(iid) is False
    clock.now = datetime(2027, 1, 3, 10, 0, tzinfo=UTC)
    await superuser_conn.execute("SELECT pg_advisory_lock(6002, hashtext($1))", str(iid))
    try:
        assert await usage.report(iid) is False  # a recount is running: try again next pass
    finally:
        await superuser_conn.execute("SELECT pg_advisory_unlock(6002, hashtext($1))", str(iid))
    assert await superuser_conn.fetchval("SELECT count(*) FROM usage_reports WHERE institution_id = $1", iid) == 0
    assert mailer.outbox == []

    # A day an hourly pass counted only in part (and before a price was set) is brought up to
    # date and priced; a day with no messages left keeps its figures and its price.
    await superuser_conn.execute(
        "INSERT INTO usage_daily (institution_id, bot_id, day, questions) VALUES ($1, $2, DATE '2026-12-10', 1)",
        iid, content.bot,
    )
    await superuser_conn.execute(
        "INSERT INTO usage_daily (institution_id, bot_id, day, questions, tokens_in, cost_micro_usd)"
        " VALUES ($1, $2, DATE '2026-12-20', 5, 50, 777)",
        iid, content.bot,
    )
    assert await usage.report(iid) is True
    assert [m.to for m in mailer.outbox] == [owner.email] and "Soru: 7" in mailer.outbox[0].text
    assert await superuser_conn.fetchval(
        "SELECT cost_micro_usd FROM usage_daily WHERE institution_id = $1 AND day = DATE '2026-12-20'", iid
    ) == 777
    assert await superuser_conn.fetchval(
        "SELECT cost_micro_usd FROM usage_daily WHERE institution_id = $1 AND day = DATE '2026-12-10'", iid
    ) == 0


async def test_a_month_without_usage_is_marked_but_not_mailed(panel_app, http, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    await join(panel_app, http, clock, superuser_conn, iid, "owner")
    clock.now = datetime(2027, 1, 3, 10, 0, tzinfo=UTC)
    mailer = FakeMailer()
    assert await aggregator(panel_app, clock, mailer=mailer).report(iid) is False
    assert mailer.outbox == []
    assert await superuser_conn.fetchval("SELECT period FROM usage_reports WHERE institution_id = $1", iid) == "2026-12"


async def test_a_member_reads_the_report_per_day_and_bot(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, viewer, content = await setup(panel_app, http, clock, superuser_conn)
    await seed(superuser_conn, iid, content.bot, clock.now)
    await aggregator(panel_app, clock).compute(iid)
    gone = uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO usage_daily (institution_id, bot_id, day, questions, tokens_in, cost_micro_usd) VALUES ($1, $2, $3, 1, 7, 7)",
        iid, gone, date(2026, 12, 2),
    )
    other_iid, other_pid = await new_institution(superuser_conn)
    other = await seed_content(superuser_conn, other_iid, "Baska")
    await seed(superuser_conn, other_iid, other.bot, clock.now)
    await aggregator(panel_app, clock).compute(other_iid)

    response = await req(http, "GET", f"/{pid}/usage?days=7", viewer)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["days"], body["first_day"], body["last_day"]) == (7, "2026-12-01", "2026-12-07")
    assert body["totals"]["questions"] == 5 and body["totals"]["tokens_in"] == 1507
    assert body["totals"]["cost_micro_usd"] == 2340 + 7
    assert body["totals"]["cost_per_question_micro_usd"] == (2340 + 7) // 5
    assert [d["day"] for d in body["daily"]][0] == "2026-12-01" and len(body["daily"]) == 7
    assert body["daily"][0]["questions"] == 0 and body["daily"][1]["questions"] == 1
    names = {(b["bot_id"], b["bot_name"]): b["questions"] for b in body["bots"]}
    assert names == {(content.bot_public, "Sohbet bot"): 4, (None, None): 1}
    assert body["computed_at"] is not None

    assert_problem(await req(http, "GET", f"/{other_pid}/usage", viewer), 404)
    assert (await req(http, "GET", f"/{pid}/usage?days=8", viewer)).status_code == 422


async def test_tokens_found_at_the_month_end_take_todays_price_and_the_rest_keep_theirs(panel_app, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Fiyat")
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", content.conversation)
    c = await conversation(superuser_conn, iid, content.bot, datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    await message(superuser_conn, iid, content.bot, c, "user", "Harç?")
    answer = await message(superuser_conn, iid, content.bot, c, "assistant", "1500 TL.")
    await trace(superuser_conn, iid, content.bot, answer, tokens_in=2000, tokens_out=0, cost=0, cache_hit=False)
    # Stored earlier with 1000 tokens at an older price: 5000 micro-dollars.
    await superuser_conn.execute(
        "INSERT INTO usage_daily (institution_id, bot_id, day, questions, tokens_in, cost_micro_usd)"
        " VALUES ($1, $2, DATE '2026-12-10', 1, 1000, 5000)",
        iid, content.bot,
    )
    clock.now = datetime(2027, 1, 3, 10, 0, tzinfo=UTC)
    async with tenant_session(panel_app.state.db, iid) as s:
        await aggregator(panel_app, clock)._recount_month(s, iid, date(2026, 12, 1), date(2026, 12, 31))
    row = await superuser_conn.fetchrow(
        "SELECT tokens_in, cost_micro_usd FROM usage_daily WHERE institution_id = $1 AND day = DATE '2026-12-10'", iid
    )
    assert (row["tokens_in"], row["cost_micro_usd"]) == (2000, 5000 + 1000)  # 1000 more tokens at $1/M


async def test_the_month_end_prices_purged_days_and_never_hides_unpriced_tokens(panel_app, clock, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    bot = uuid.uuid4()
    # Stored before a price was set; their messages are gone (retention).
    await superuser_conn.execute(
        "INSERT INTO usage_daily (institution_id, bot_id, day, questions, tokens_in, tokens_out)"
        " VALUES ($1, $2, DATE '2026-12-05', 1, 3000, 500)",
        iid, bot,
    )
    clock.now = datetime(2027, 1, 3, 10, 0, tzinfo=UTC)
    async with tenant_session(panel_app.state.db, iid) as s:
        await aggregator(panel_app, clock)._recount_month(s, iid, date(2026, 12, 1), date(2026, 12, 31))
    assert await superuser_conn.fetchval("SELECT cost_micro_usd FROM usage_daily WHERE institution_id = $1", iid) == 3000 + 2000

    # Without a price, a priced day whose tokens grew becomes unknown, not a known undercount.
    content = await seed_content(superuser_conn, iid, "Fiyatsiz")
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", content.conversation)
    c = await conversation(superuser_conn, iid, content.bot, datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    answer = await message(superuser_conn, iid, content.bot, c, "assistant", "1500 TL.")
    await trace(superuser_conn, iid, content.bot, answer, tokens_in=2000, tokens_out=0, cost=0, cache_hit=False)
    await superuser_conn.execute(
        "INSERT INTO usage_daily (institution_id, bot_id, day, tokens_in, cost_micro_usd) VALUES ($1, $2, DATE '2026-12-10', 1000, 5000)",
        iid, content.bot,
    )
    async with tenant_session(panel_app.state.db, iid) as s:
        await aggregator(panel_app, clock, Prices())._recount_month(s, iid, date(2026, 12, 1), date(2026, 12, 31))
    assert await superuser_conn.fetchval(
        "SELECT cost_micro_usd FROM usage_daily WHERE institution_id = $1 AND day = DATE '2026-12-10'", iid
    ) is None
