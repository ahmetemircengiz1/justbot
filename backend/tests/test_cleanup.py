# covers: OPS-060, SEC-132
"""Daily cleanups (#163): sessions and invites 30 days past expiry go, newer ones stay; finished
jobs past 90 days go unless a gate run points at them (a crawl target's pointer is the same query); both are idempotent."""

from __future__ import annotations

import os
import uuid

import pytest

from app.db import tenant_session
from app.services.ops.cleanup import purge_finished_jobs, purge_identity, purge_institution_jobs
from tests.content_seed import public, seed_content
from tests.test_members import new_institution
from tests.test_panel_login import make_account
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]


async def session(conn, uid: uuid.UUID, ended_days_ago: int) -> uuid.UUID:
    sid = uuid.uuid4()
    await conn.execute(
        "INSERT INTO user_sessions (id, user_id, family_id, family_public_id, refresh_token_hash, created_at, last_used_at,"
        " expires_at) VALUES ($1, $2, $3, $4, $5, now() - make_interval(days => $6 + 14), now() - make_interval(days => $6 + 14),"
        " now() - make_interval(days => $6))",
        sid, uid, uuid.uuid4(), public("fam"), os.urandom(32), ended_days_ago,
    )
    return sid


async def invite(conn, iid: uuid.UUID, ended_days_ago: int) -> uuid.UUID:
    vid = uuid.uuid4()
    await conn.execute(
        "INSERT INTO invites (id, public_id, institution_id, email, role, token_hash, created_at, expires_at)"
        " VALUES ($1, $2, $3, $4, 'viewer', $5, now() - make_interval(days => $6 + 3), now() - make_interval(days => $6))",
        vid, public("inv"), iid, f"x-{vid.hex[:8]}@example.edu.tr", os.urandom(32), ended_days_ago,
    )
    return vid


async def test_old_sessions_and_invites_go_and_recent_ones_stay(panel_app, superuser_conn) -> None:
    uid, _ = await make_account(panel_app)
    iid, _ = await new_institution(superuser_conn)
    old_s, new_s, live_s = await session(superuser_conn, uid, 40), await session(superuser_conn, uid, 10), await session(superuser_conn, uid, -1)
    old_i, new_i = await invite(superuser_conn, iid, 40), await invite(superuser_conn, iid, 10)
    assert await purge_identity(panel_app.state.db, batch=1) >= 2
    sessions = {r["id"] for r in await superuser_conn.fetch("SELECT id FROM user_sessions WHERE user_id = $1", uid)}
    invites = {r["id"] for r in await superuser_conn.fetch("SELECT id FROM invites WHERE institution_id = $1", iid)}
    assert sessions == {new_s, live_s} and old_s not in sessions
    assert invites == {new_i} and old_i not in invites
    assert await purge_identity(panel_app.state.db) == 0


async def test_a_tenant_session_purges_nothing(panel_app, superuser_conn) -> None:
    from sqlalchemy import text

    uid, _ = await make_account(panel_app)
    old = await session(superuser_conn, uid, 40)
    iid, _ = await new_institution(superuser_conn)
    async with tenant_session(panel_app.state.db, iid) as s:
        assert (await s.execute(text("SELECT purge_expired_identity(100)"))).scalar_one() == 0
    assert await superuser_conn.fetchval("SELECT count(*) FROM user_sessions WHERE id = $1", old) == 1


async def test_finished_jobs_past_their_history_go_unless_still_named(panel_app, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Isler")

    async def job(state: str, age_days: int) -> uuid.UUID:
        jid = uuid.uuid4()
        await superuser_conn.execute(
            "INSERT INTO jobs (id, public_id, institution_id, bot_id, document_version_id, kind, state, error_code, finished_at)"
            " VALUES ($1, $2, $3, $4, $5, 'ingest', $6::varchar, CASE WHEN $6::varchar = 'failed' THEN 'internal' END,"
            " CASE WHEN $6::varchar IN ('done', 'failed') THEN now() - make_interval(days => $7) END)",
            jid, public("job"), iid, content.bot, content.version, state, age_days,
        )
        return jid

    old_done, old_failed, recent, running = await job("done", 100), await job("failed", 100), await job("done", 10), await job("queued", 0)
    gated = await job("done", 100)
    await superuser_conn.execute(
        "INSERT INTO gate_runs (id, public_id, institution_id, bot_id, job_id, content_version, gate_version, estimate_tokens, created_by)"
        " VALUES ($1, $2, $3, $4, $5, 1, 1, 0, 'usr_x')",
        uuid.uuid4(), public("gate"), iid, content.bot, gated,
    )
    # The seeded ingest job finished just now: it stays too.
    assert await purge_institution_jobs(panel_app.state.db, iid, batch=1) == 2
    left = {r["id"] for r in await superuser_conn.fetch("SELECT id FROM jobs WHERE institution_id = $1", iid)}
    assert {recent, running, gated} <= left and not {old_done, old_failed} & left
    assert await purge_finished_jobs(panel_app.state.db) >= 0
    assert await purge_institution_jobs(panel_app.state.db, iid) == 0


async def test_a_cleanup_out_of_budget_stops_without_failing(panel_app, superuser_conn) -> None:
    from datetime import timedelta

    uid, _ = await make_account(panel_app)
    old = await session(superuser_conn, uid, 40)
    assert await purge_identity(panel_app.state.db, budget=timedelta(0)) == 0
    assert await purge_finished_jobs(panel_app.state.db, budget=timedelta(0)) == 0
    assert await superuser_conn.fetchval("SELECT count(*) FROM user_sessions WHERE id = $1", old) == 1
    assert await purge_identity(panel_app.state.db) >= 1
