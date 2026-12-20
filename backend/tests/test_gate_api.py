# covers: EVL-050, EVL-053, API-060
"""The publish gate in the panel: the estimate, starting a run, reading it back; who may."""

from __future__ import annotations

from datetime import timedelta

import asyncpg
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
    assert (await req(http, "GET", gate(pid, bot), editor)).json() == {"run": None, "governing": None, "startable": True}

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


async def test_a_fresh_passed_result_comes_back_instead_of_a_new_run(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    fresh = await seed_gate_run(superuser_conn, bot, clock() - timedelta(hours=1))
    found = (await req(http, "POST", gate(pid, bot), owner)).json()
    assert (found["id"], found["state"], found["current"]) == (fresh, "passed", True)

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


async def test_the_run_a_publish_goes_through_is_named_apart_from_the_newest(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]

    async def shown() -> tuple[str | None, str | None]:
        body = (await req(http, "GET", gate(pid, bot), owner)).json()
        return tuple(None if body[key] is None else body[key]["id"] for key in ("run", "governing"))  # type: ignore[return-value]

    stale = await seed_gate_run(superuser_conn, bot, clock() - timedelta(hours=25))
    assert await shown() == (stale, None)  # past 24 hours: shown, but a publish needs a new run
    passed = await seed_gate_run(superuser_conn, bot, clock() - timedelta(hours=2))
    assert await shown() == (passed, passed)
    failing = await seed_gate_run(superuser_conn, bot, None, outcome=None, job_state="failed", error_code="provider_failed")
    assert await shown() == (failing, passed)  # an outage later does not take the pass away
    security = await seed_gate_run(superuser_conn, bot, clock() - timedelta(days=3), outcome="failed")
    assert await shown() == (failing, security)  # however old, it comes before the pass


async def test_a_start_is_offered_only_when_it_would_make_a_new_run(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]

    async def startable() -> bool:
        return (await req(http, "GET", gate(pid, bot), owner)).json()["startable"]

    run = (await req(http, "POST", gate(pid, bot), owner)).json()["id"]
    assert await startable() is False  # queued: it measures whatever the bot holds when it begins
    await superuser_conn.execute(
        "UPDATE jobs SET state = 'evaluating' WHERE id = (SELECT job_id FROM gate_runs WHERE public_id = $1)", run
    )
    assert await startable() is False
    await superuser_conn.execute("UPDATE bots SET content_version = content_version + 1 WHERE public_id = $1", bot)
    assert await startable() is True  # it measures the content before the change
    assert (await req(http, "POST", gate(pid, bot), owner)).json()["id"] != run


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


async def test_a_result_failed_outside_the_attacks_may_be_measured_again(panel_app, http, clock, superuser_conn) -> None:
    # Answers vary between runs: a borderline result is not locked in for 24 hours.
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    failed = await seed_gate_run(superuser_conn, bot, clock() - timedelta(hours=1), outcome="overridable")
    again = (await req(http, "POST", gate(pid, bot), owner)).json()
    assert again["id"] != failed and again["state"] == "queued"
    assert (await req(http, "GET", gate(pid, bot), owner)).json()["run"]["id"] == again["id"]


async def test_a_security_failure_holds_until_the_content_changes(panel_app, http, clock, superuser_conn) -> None:
    # covers: EVL-052 (runs are not repeated until one happens to pass)
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    failed = await seed_gate_run(superuser_conn, bot, clock() - timedelta(days=3), outcome="failed")
    again = (await req(http, "POST", gate(pid, bot), owner)).json()
    assert (again["id"], again["state"], again["current"]) == (failed, "failed", True)
    await seed_gate_run(superuser_conn, bot, clock())  # a later pass of the same content lifts nothing
    refused = await req(http, "POST", f"/{pid}/bots/{bot}/publish", owner, {})
    assert_problem(refused, 409)
    assert refused.json()["code"] == "gate_security_failed"

    await superuser_conn.execute("UPDATE bots SET content_version = content_version + 1 WHERE public_id = $1", bot)
    assert (await req(http, "POST", gate(pid, bot), owner)).json()["id"] == failed  # a new version, the same passages
    # Other passages (as if a document changed): measured afresh.
    await superuser_conn.execute("UPDATE gate_runs SET content_hash = 'other' WHERE public_id = $1", failed)
    assert (await req(http, "POST", gate(pid, bot), owner)).json()["id"] != failed


async def test_a_run_of_older_content_is_not_handed_back(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    running = await seed_gate_run(superuser_conn, bot, None, outcome=None, job_state="evaluating")
    assert (await req(http, "POST", gate(pid, bot), owner)).json()["id"] == running
    await superuser_conn.execute("UPDATE bots SET content_version = content_version + 1 WHERE public_id = $1", bot)
    assert (await req(http, "POST", gate(pid, bot), owner)).json()["id"] != running


async def test_a_queued_run_measures_the_content_it_finds(panel_app, http, clock, superuser_conn) -> None:
    # The worker pins the version when it picks the run up: a queued run is not started twice.
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    queued = (await req(http, "POST", gate(pid, bot), owner)).json()["id"]
    await superuser_conn.execute("UPDATE bots SET content_version = content_version + 1 WHERE public_id = $1", bot)
    assert (await req(http, "POST", gate(pid, bot), owner)).json()["id"] == queued
    assert await superuser_conn.fetchval("SELECT count(*) FROM gate_runs WHERE institution_id = $1", iid) == 1


async def test_runs_started_for_a_bot_are_limited_per_day(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    for hours in (1, 2, 3, 4):
        await seed_gate_run(superuser_conn, bot, clock() - timedelta(hours=hours), outcome="overridable")
    await seed_gate_run(superuser_conn, bot, clock() - timedelta(hours=25), outcome="overridable")  # a day ago
    assert (await req(http, "POST", gate(pid, bot), owner)).status_code == 202  # the fifth today
    await superuser_conn.execute(
        "UPDATE gate_runs g SET outcome = 'overridable', finished_at = $2 FROM jobs j"
        " WHERE j.id = g.job_id AND g.institution_id = $1 AND g.outcome IS NULL", iid, clock()
    )
    for state in ("evaluating", "done"):  # the path a gate job takes
        await superuser_conn.execute(
            "UPDATE jobs SET state = $2 WHERE institution_id = $1 AND kind = 'gate' AND state <> 'done'", iid, state
        )
    limited = await req(http, "POST", gate(pid, bot), owner)
    assert_problem(limited, 429)
    assert limited.json()["code"] == "rate_limited"


async def test_gate_jobs_stay_out_of_the_content_job_list(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    await req(http, "POST", gate(pid, bot), owner)
    await seed_gate_run(superuser_conn, bot, None, outcome=None, job_state="evaluating")
    listed = await req(http, "GET", f"/{pid}/jobs", owner)
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []
    job = await superuser_conn.fetchval("SELECT public_id FROM jobs WHERE institution_id = $1 LIMIT 1", iid)
    assert_problem(await req(http, "GET", f"/{pid}/jobs/{job}", owner), 404)


@pytest.mark.parametrize(
    ("status", "reason", "override"),
    [("paused", None, False), ("published", None, True), ("published", "kısa", False)],
)
async def test_the_database_keeps_a_reason_on_every_change_but_a_passed_publish(
    panel_app, http, clock, superuser_conn, status, reason, override
) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    run = await seed_gate_run(superuser_conn, bot, clock())
    insert = (
        "INSERT INTO bot_status_changes (id, institution_id, bot_id, status, reason, content_version, actor_id,"
        " created_at, gate_run_id, override) SELECT gen_random_uuid(), b.institution_id, b.id, $2, $3, 1, 'usr_x',"
        " now(), g.id, $4 FROM bots b JOIN gate_runs g ON g.bot_id = b.id AND g.public_id = $5 WHERE b.public_id = $1"
    )
    with pytest.raises(asyncpg.CheckViolationError):
        await superuser_conn.execute(insert, bot, status, reason, override, run)
    await superuser_conn.execute(insert, bot, "published", None, False, run)  # the one change with none



async def test_a_run_that_failed_unmeasured_does_not_use_up_the_day(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    for _ in range(5):  # outages and restarts: errored, never measured
        await seed_gate_run(superuser_conn, bot, None, outcome=None, job_state="failed", error_code="provider_failed")
    await superuser_conn.execute("UPDATE gate_runs SET tokens_in = 0, tokens_out = 0 WHERE institution_id = $1", iid)
    assert (await req(http, "POST", gate(pid, bot), owner)).status_code == 202



async def test_a_run_that_failed_after_paying_uses_up_the_day(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    for _ in range(5):  # each spent tokens before it failed (the seed books 10 + 5)
        await seed_gate_run(superuser_conn, bot, None, outcome=None, job_state="failed", error_code="content_changed")
    assert_problem(await req(http, "POST", gate(pid, bot), owner), 429)



async def test_a_security_failure_is_not_lifted_by_renaming_the_bot(panel_app, http, clock, superuser_conn) -> None:
    # covers: EVL-052
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    failed = await seed_gate_run(superuser_conn, bot, clock() - timedelta(hours=1), outcome="failed")
    renamed = await req(http, "PATCH", f"/{pid}/bots/{bot}", owner, {"name": "Yeni Ad Botu"})
    assert renamed.status_code == 200, renamed.text
    again = (await req(http, "POST", gate(pid, bot), owner)).json()
    assert (again["id"], again["state"], again["current"]) == (failed, "failed", True)
    await seed_gate_run(superuser_conn, bot, clock())  # a pass of the renamed bot lifts nothing
    refused = await req(http, "POST", f"/{pid}/bots/{bot}/publish", owner, {})
    assert refused.json()["code"] == "gate_security_failed"


async def test_a_reclaimed_run_uses_up_the_day(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()["id"]
    for _ in range(5):  # restarted mid-run: what they spent was never written
        await seed_gate_run(superuser_conn, bot, None, outcome=None, job_state="failed", error_code="internal")
    await superuser_conn.execute("UPDATE gate_runs SET tokens_in = 0, tokens_out = 0 WHERE institution_id = $1", iid)
    # Never begun (no worker could run them): they used nothing.
    assert (await req(http, "POST", gate(pid, bot), owner)).status_code == 202
    await superuser_conn.execute("UPDATE gate_runs SET started_at = now() WHERE institution_id = $1 AND outcome IS NULL", iid)
    await superuser_conn.execute("UPDATE jobs SET state = 'evaluating' WHERE institution_id = $1 AND state = 'queued'", iid)
    await superuser_conn.execute(
        "UPDATE jobs SET state = 'failed', error_code = 'internal' WHERE institution_id = $1 AND state = 'evaluating'", iid
    )
    assert_problem(await req(http, "POST", gate(pid, bot), owner), 429)  # begun, then reclaimed
