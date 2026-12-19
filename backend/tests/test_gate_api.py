# covers: EVL-050, EVL-053, API-060
"""The publish gate in the panel: the estimate, starting a run, reading it back; who may."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.gate_seed import seed_gate_run
from tests.test_bots import assert_problem, create
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db]


def gate(pid: str, bot: str, tail: str = "") -> str:
    return f"/{pid}/bots/{bot}/gate{tail}"


async def test_an_editor_sees_the_estimate_and_starts_one_run(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    bot = (await create(http, pid, owner)).json()["id"]

    estimate = await req(http, "GET", gate(pid, bot, "/estimate"), editor)
    assert estimate.status_code == 200, estimate.text
    assert estimate.json()["tokens"] > 0
    assert (await req(http, "GET", gate(pid, bot), editor)).json() == {"run": None}

    started = await req(http, "POST", gate(pid, bot), editor)
    assert started.status_code == 202, started.text
    run = started.json()
    assert (run["state"], run["current"], run["items"]) == ("queued", False, [])
    job = await superuser_conn.fetchrow(
        "SELECT j.id, j.kind, j.state FROM jobs j JOIN gate_runs g ON g.job_id = j.id WHERE g.public_id = $1", run["id"]
    )
    assert (job["kind"], job["state"]) == ("gate", "queued")
    assert (iid, job["id"]) in panel_app.state.job_queue.enqueued

    again = await req(http, "POST", gate(pid, bot), owner)  # still queued: the same run comes back
    assert again.json()["id"] == run["id"]
    assert await superuser_conn.fetchval("SELECT count(*) FROM gate_runs WHERE institution_id = $1", iid) == 1
    assert (await req(http, "GET", gate(pid, bot), editor)).json()["run"]["id"] == run["id"]
    assert (await req(http, "GET", gate(pid, bot, f"/{run['id']}"), editor)).json()["state"] == "queued"
    assert await superuser_conn.fetchval(
        "SELECT count(*) FROM audit_log WHERE institution_id = $1 AND action = 'bot.gate_started'", iid
    ) == 1


async def test_a_fresh_result_comes_back_instead_of_a_new_run(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    fresh = await seed_gate_run(superuser_conn, bot, clock() - timedelta(hours=1), outcome="overridable")
    found = (await req(http, "POST", gate(pid, bot), owner)).json()
    assert (found["id"], found["state"], found["current"]) == (fresh, "overridable", True)

    older = clock() - timedelta(hours=24, seconds=1)  # past 24 hours: a new run
    await superuser_conn.execute("UPDATE gate_runs SET finished_at = $1 WHERE public_id = $2", older, fresh)
    renewed = (await req(http, "POST", gate(pid, bot), owner)).json()
    assert renewed["id"] != fresh and renewed["state"] == "queued"
    assert (await req(http, "GET", gate(pid, bot, f"/{fresh}"), owner)).json()["current"] is False


async def test_a_content_change_needs_a_new_run(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    old = await seed_gate_run(superuser_conn, bot, clock())
    await superuser_conn.execute("UPDATE bots SET content_version = content_version + 1 WHERE public_id = $1", bot)
    assert (await req(http, "GET", gate(pid, bot, f"/{old}"), owner)).json()["current"] is False
    assert (await req(http, "POST", gate(pid, bot), owner)).json()["id"] != old


async def test_a_failed_job_shows_its_code(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    run = await seed_gate_run(superuser_conn, bot, None, outcome=None, job_state="failed", error_code="insufficient_content")
    shown = (await req(http, "GET", gate(pid, bot, f"/{run}"), owner)).json()
    assert (shown["state"], shown["error_code"]) == ("error", "insufficient_content")
    assert (await req(http, "POST", gate(pid, bot), owner)).json()["id"] != run  # a failed run is not reused


async def test_a_viewer_cannot_see_or_start_the_gate(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    bot = (await create(http, pid, owner)).json()["id"]
    run = await seed_gate_run(superuser_conn, bot, clock())
    for method, path in (
        ("GET", gate(pid, bot, "/estimate")), ("POST", gate(pid, bot)), ("GET", gate(pid, bot)),
        ("GET", gate(pid, bot, f"/{run}")),
    ):
        assert_problem(await req(http, method, path, viewer), 403)
    assert await superuser_conn.fetchval("SELECT count(*) FROM gate_runs WHERE institution_id = $1", iid) == 1


async def test_another_institutions_bot_and_run_are_not_found(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    other_iid, other_pid = await new_institution(superuser_conn)
    other_owner = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    other_bot = (await create(http, other_pid, other_owner)).json()["id"]
    other_run = await seed_gate_run(superuser_conn, other_bot, clock())
    assert_problem(await req(http, "POST", gate(pid, other_bot), owner), 404)
    assert_problem(await req(http, "GET", gate(pid, bot, f"/{other_run}"), owner), 404)  # not this bot's
    assert_problem(await req(http, "GET", gate(pid, bot, "/gate_unknown"), owner), 404)
    assert await superuser_conn.fetchval("SELECT count(*) FROM gate_runs WHERE institution_id = $1", iid) == 0
