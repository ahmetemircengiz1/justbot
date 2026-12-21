# covers: SEC-132, OPS-060
"""Conversation retention (#163): conversations past their expiry go with their messages,
traces and ratings, one institution at a time; a fresh one, one in its grace hour and another
institution's stay; a second pass deletes nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.services.chat.retention import GRACE, purge_expired, purge_institution
from tests.content_seed import seed_content
from tests.test_conversations import conversation, message
from tests.test_dashboard import trace
from tests.test_members import new_institution
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]


async def counts(conn, iid) -> tuple[int, int, int]:
    return (
        await conn.fetchval("SELECT count(*) FROM conversations WHERE institution_id = $1", iid),
        await conn.fetchval("SELECT count(*) FROM messages WHERE institution_id = $1", iid),
        await conn.fetchval("SELECT count(*) FROM query_traces WHERE institution_id = $1", iid),
    )


async def seeded(conn, tag: str):
    iid, _ = await new_institution(conn)
    content = await seed_content(conn, iid, tag)
    await conn.execute("DELETE FROM conversations WHERE institution_id = $1", iid)
    now = datetime.now(UTC)
    made = {}
    for key, left in (("old", -GRACE - timedelta(hours=1)), ("grace", -GRACE / 2), ("fresh", timedelta(days=30))):
        c = await conversation(conn, iid, content.bot, now, age=timedelta(days=91), left=left)
        await message(conn, iid, content.bot, c, "user", "Harc ne kadar?")
        answer = await message(conn, iid, content.bot, c, "assistant", "1500 TL.", rating="up")
        await trace(conn, iid, content.bot, answer, tokens_in=10, tokens_out=5, cost=1, cache_hit=False)
        made[key] = c
    return iid, made


async def test_expired_conversations_go_with_their_messages_and_traces(panel_app, superuser_conn) -> None:
    iid, made = await seeded(superuser_conn, "Saklama")
    other, _ = await seeded(superuser_conn, "Baska")
    assert await purge_institution(panel_app.state.db, iid, batch=1) == 1
    assert await counts(superuser_conn, iid) == (2, 4, 2)
    left = {r["id"] for r in await superuser_conn.fetch("SELECT id FROM conversations WHERE institution_id = $1", iid)}
    assert left == {made["grace"].id, made["fresh"].id}
    assert await superuser_conn.fetchval("SELECT count(*) FROM feedback WHERE institution_id = $1", iid) == 2
    # Another institution is untouched by this one's pass.
    assert await counts(superuser_conn, other) == (3, 6, 3)
    # Idempotent: a second pass finds nothing.
    assert await purge_institution(panel_app.state.db, iid) == 0
    assert await counts(superuser_conn, iid) == (2, 4, 2)


async def test_the_worker_pass_covers_every_institution(panel_app, superuser_conn) -> None:
    first, _ = await seeded(superuser_conn, "Bir")
    second, _ = await seeded(superuser_conn, "Iki")
    assert await purge_expired(panel_app.state.db) >= 2
    assert await counts(superuser_conn, first) == (2, 4, 2)
    assert await counts(superuser_conn, second) == (2, 4, 2)
    assert await purge_expired(panel_app.state.db) == 0


async def test_a_pass_out_of_budget_stops_and_counts_as_done(panel_app, superuser_conn) -> None:
    iid, _ = await seeded(superuser_conn, "Butce")
    gone = await purge_expired(panel_app.state.db, budget=timedelta(0))
    assert gone == 0 and type(gone).__name__ == "Partial"
    assert await counts(superuser_conn, iid) == (3, 6, 3)  # nothing deleted, no error
    assert await purge_expired(panel_app.state.db) >= 1
    assert await counts(superuser_conn, iid) == (2, 4, 2)


async def test_one_failing_institution_is_a_backlog_not_a_failed_run(panel_app, superuser_conn, monkeypatch) -> None:
    from app.services.chat import retention
    from app.services.ops.schedule import Partial

    iid, _ = await seeded(superuser_conn, "Hata")
    await seeded(superuser_conn, "Saglam")  # another institution that still works
    real = retention.purge_institution

    async def flaky(db, institution_id, **kw):
        if institution_id == iid:
            raise RuntimeError("broken")
        return await real(db, institution_id, **kw)

    monkeypatch.setattr(retention, "purge_institution", flaky)
    assert isinstance(await retention.purge_expired(panel_app.state.db), Partial)

    async def broken(db, institution_id, **kw):
        raise RuntimeError("broken")

    monkeypatch.setattr(retention, "purge_institution", broken)
    with pytest.raises(RuntimeError):
        await retention.purge_expired(panel_app.state.db)
