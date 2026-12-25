# covers: OPS-060, OPS-030
"""Scheduled worker jobs (#163): across workers a job runs once per interval and never twice at
the same time; a failed or dead run never blocks the next one; the metrics read the outcome."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.services.observability import metrics
from app.services.ops.schedule import Job, JobState, Scheduler, job_states
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]


def name() -> str:
    return "t" + uuid.uuid4().hex[:12]


async def row(conn, job: str):
    return await conn.fetchrow("SELECT * FROM scheduled_jobs WHERE name = $1", job)


async def test_two_workers_never_run_a_job_at_the_same_time(panel_app) -> None:
    db = panel_app.state.db
    running, runs, release = 0, 0, asyncio.Event()
    most = 0

    async def slow() -> None:
        nonlocal running, runs, most
        running += 1
        runs += 1
        most = max(most, running)
        await release.wait()
        running -= 1

    job = Job(name(), timedelta(seconds=1), slow)
    first = asyncio.create_task(Scheduler(db).run_once(job))
    for _ in range(200):
        if runs:
            break
        await asyncio.sleep(0.01)
    # Another worker, while the first one runs, and later than the interval: still skipped.
    await asyncio.sleep(1.0)
    assert await Scheduler(db).run_once(job) is None
    release.set()
    assert await first is True
    assert (runs, most) == (1, 1)


async def test_many_workers_waking_together_run_a_job_once(panel_app) -> None:
    db = panel_app.state.db
    runs = 0

    async def count() -> None:
        nonlocal runs
        runs += 1

    job = Job(name(), timedelta(hours=1), count)
    outcomes = await asyncio.gather(*(Scheduler(db).run_once(job) for _ in range(5)))
    assert runs == 1 and outcomes.count(True) == 1 and outcomes.count(None) == 4
    # Within the interval nobody runs it again, even with the lease free.
    assert await Scheduler(db).run_once(job) is None and runs == 1


async def test_the_next_interval_runs_it_again(panel_app, superuser_conn) -> None:
    db = panel_app.state.db
    runs = 0

    async def count() -> None:
        nonlocal runs
        runs += 1

    job = Job(name(), timedelta(minutes=10), count)
    assert await Scheduler(db).run_once(job) is True
    await superuser_conn.execute(
        "UPDATE scheduled_jobs SET last_started_at = last_started_at - interval '10 minutes' WHERE name = $1", job.name
    )
    assert await Scheduler(db).run_once(job) is True
    assert runs == 2
    state = await row(superuser_conn, job.name)
    assert state["lease_until"] is None and state["last_ok_at"] is not None and state["every_seconds"] == 600


async def test_a_failed_run_is_recorded_and_frees_the_job(panel_app, superuser_conn) -> None:
    db = panel_app.state.db

    async def fail() -> None:
        raise RuntimeError("the database went away")

    job = Job(name(), timedelta(seconds=1), fail)
    assert await Scheduler(db).run_once(job) is False
    state = await row(superuser_conn, job.name)
    assert state["lease_until"] is None and state["last_failed_at"] is not None and state["last_ok_at"] is None


async def test_a_dead_workers_lease_lapses_and_its_late_end_frees_nothing(panel_app, superuser_conn) -> None:
    db = panel_app.state.db
    gate = asyncio.Event()
    runs = 0

    async def held() -> None:
        nonlocal runs
        runs += 1
        if runs == 1:
            await gate.wait()

    job = Job(name(), timedelta(seconds=1), held, lease=timedelta(seconds=30))
    stuck = asyncio.create_task(Scheduler(db).run_once(job))
    for _ in range(200):
        if runs:
            break
        await asyncio.sleep(0.01)
    # The first worker is gone as far as the table knows: its lease ran out.
    await superuser_conn.execute(
        "UPDATE scheduled_jobs SET lease_until = now() - interval '1 second',"
        " last_started_at = now() - interval '1 minute' WHERE name = $1",
        job.name,
    )
    second_gate = asyncio.Event()

    async def second_run() -> None:
        await second_gate.wait()

    taken = asyncio.create_task(Scheduler(db).run_once(Job(job.name, job.every, second_run, lease=job.lease)))
    for _ in range(200):
        state = await row(superuser_conn, job.name)
        if state["lease_until"] is not None and state["lease_until"] > datetime.now(UTC) - timedelta(seconds=5):
            break
        await asyncio.sleep(0.01)
    gate.set()
    assert await stuck is True
    # The late first run did not free the second worker's lease.
    assert (await row(superuser_conn, job.name))["lease_until"] is not None
    second_gate.set()
    assert await taken is True
    assert (await row(superuser_conn, job.name))["lease_until"] is None


async def test_a_cancel_stops_the_loop_and_frees_the_lease(panel_app, superuser_conn) -> None:
    db = panel_app.state.db
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.sleep(3600)

    job = Job(name(), timedelta(seconds=1), forever)
    task = asyncio.create_task(Scheduler(db).forever(job))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    state = await row(superuser_conn, job.name)
    assert state["lease_until"] is None and state["last_ok_at"] is None and state["last_failed_at"] is None


async def test_the_metrics_read_each_jobs_last_success(panel_app) -> None:
    db = panel_app.state.db

    async def ok() -> None:
        return None

    job = Job(name(), timedelta(minutes=5), ok)
    await Scheduler(db).run_once(job)
    states = {s.name: s for s in await job_states(db)}
    assert states[job.name].every_seconds == 300 and states[job.name].last_ok_at is not None
    metrics.scheduled_jobs([states[job.name], JobState("never_ran", 60, None, None)])
    text = metrics.exposition().decode()
    assert f'justbot_scheduled_job_interval_seconds{{name="{job.name}"}} 300.0' in text
    assert 'justbot_scheduled_job_last_ok_timestamp_seconds{name="never_ran"} 0.0' in text


async def test_a_tenant_session_sees_no_job(panel_app, superuser_conn) -> None:
    from app.db import tenant_session
    from app.models.schedule import ScheduledJob
    from sqlalchemy import select

    job = Job(name(), timedelta(minutes=5), lambda: asyncio.sleep(0))
    await Scheduler(panel_app.state.db).run_once(job)
    async with tenant_session(panel_app.state.db, uuid.uuid4()) as s:
        assert (await s.execute(select(ScheduledJob.name))).all() == []


async def test_a_running_job_keeps_its_short_lease(panel_app) -> None:
    db = panel_app.state.db
    release, runs = asyncio.Event(), 0

    async def slow() -> None:
        nonlocal runs
        runs += 1
        await release.wait()

    job = Job(name(), timedelta(milliseconds=300), slow, lease=timedelta(milliseconds=600))
    first = asyncio.create_task(Scheduler(db).run_once(job))
    # Well past the first lease and the interval: renewed, so nobody else takes it.
    for _ in range(4):
        await asyncio.sleep(0.5)
        assert await Scheduler(db).run_once(job) is None
    release.set()
    assert await first is True and runs == 1


async def test_a_refused_worker_runs_the_job_when_it_is_due_and_not_sooner(panel_app) -> None:
    db = panel_app.state.db
    runs = 0

    async def count() -> None:
        nonlocal runs
        runs += 1

    job = Job(name(), timedelta(milliseconds=600), count)
    assert await Scheduler(db).run_once(job) is True  # another worker, just now
    task = asyncio.create_task(Scheduler(db).forever(job))
    # Refused at first, it sleeps until the last start plus the interval: one more run by 1 s,
    # not one per retry.
    await asyncio.sleep(1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runs == 2


async def test_a_job_no_worker_runs_leaves_the_metrics(panel_app, superuser_conn) -> None:
    db = panel_app.state.db

    async def ok() -> None:
        return None

    live, gone = Job(name(), timedelta(minutes=5), ok), Job(name(), timedelta(minutes=5), ok)
    for job in (live, gone):
        await Scheduler(db).run_once(job)
    await superuser_conn.execute(
        "UPDATE scheduled_jobs SET seen_at = now() - interval '8 days' WHERE name = $1", gone.name
    )
    names = {s.name for s in await job_states(db)}
    assert live.name in names and gone.name not in names
    metrics.scheduled_jobs([JobState(gone.name, 300, None, None)])
    metrics.scheduled_jobs([s for s in await job_states(db) if s.name == live.name])
    text = metrics.exposition().decode()
    assert live.name in text and gone.name not in text


async def test_a_hung_run_is_cut_at_its_timeout_and_frees_the_job(panel_app, superuser_conn) -> None:
    async def hang() -> None:
        await asyncio.sleep(3600)

    job = Job(name(), timedelta(seconds=1), hang, timeout=timedelta(milliseconds=200))
    assert await Scheduler(panel_app.state.db).run_once(job) is False
    state = await row(superuser_conn, job.name)
    assert state["lease_until"] is None and state["holder"] is None and state["last_failed_at"] is not None


async def test_a_stuck_job_stays_in_the_metrics_while_a_worker_announces_it(panel_app, superuser_conn) -> None:
    db = panel_app.state.db

    async def ok() -> None:
        return None

    job = Job(name(), timedelta(minutes=5), ok)
    await Scheduler(db).run_once(job)
    # Not started for long (its lease hung, say), but a worker still runs it: still reported.
    await superuser_conn.execute(
        "UPDATE scheduled_jobs SET last_started_at = now() - interval '30 days', seen_at = now() - interval '8 days'"
        " WHERE name = $1",
        job.name,
    )
    # The interval changed in the code: the announcement carries it before any claim does.
    moved = Job(job.name, timedelta(hours=6), ok)
    announcer = asyncio.create_task(Scheduler(db).announce([moved], every=timedelta(seconds=60)))
    for _ in range(200):
        if job.name in {s.name for s in await job_states(db)}:
            break
        await asyncio.sleep(0.01)
    announcer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await announcer
    states = {s.name: s for s in await job_states(db)}
    assert states[job.name].every_seconds == 6 * 3600


async def test_a_refused_worker_waits_for_a_held_lease_not_a_second(panel_app, superuser_conn) -> None:
    db = panel_app.state.db

    async def ok() -> None:
        return None

    job = Job(name(), timedelta(seconds=30), ok)
    await Scheduler(db).run_once(job)
    # Overdue, but a (dead) worker's lease runs 20 s more: wait for it, not for a second.
    await superuser_conn.execute(
        "UPDATE scheduled_jobs SET last_started_at = now() - interval '40 seconds',"
        " lease_until = now() + interval '20 seconds' WHERE name = $1",
        job.name,
    )
    wait = await Scheduler(db)._next_due(job)
    assert timedelta(seconds=15) < wait <= timedelta(seconds=20)
    assert Job("x", timedelta(seconds=10), ok).limit == timedelta(minutes=15)
    assert Job("x", timedelta(hours=1), ok).limit == timedelta(minutes=54)  # cut before the next run
    # A limit a healthy run could reach the stale alert with is refused at start.
    with pytest.raises(ValueError):
        Job("x", timedelta(hours=1), ok, timeout=timedelta(hours=2, minutes=16))


def test_every_worker_job_is_cut_before_its_stale_alert() -> None:
    import ast
    import inspect

    from app.workers import tasks

    source = inspect.getsource(tasks)
    found = 0
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Job":
            names = {**vars(tasks), "settings": None}
            every = node.args[1]
            if isinstance(every, ast.Call):  # the recovery interval comes from the settings
                every_value = timedelta(seconds=tasks.get_settings().job_recovery_interval_seconds)
            else:
                every_value = eval(compile(ast.Expression(every), "tasks", "eval"), names)  # noqa: S307 - our own source
            timeout = next((k.value for k in node.keywords if k.arg == "timeout"), None)
            timeout_value = None if timeout is None else eval(compile(ast.Expression(timeout), "tasks", "eval"), names)  # noqa: S307
            Job(node.args[0].value, every_value, lambda: asyncio.sleep(0), timeout=timeout_value)
            found += 1
    assert found >= 12


def test_no_daily_worker_job_holds_a_hung_run_for_hours() -> None:
    import inspect

    from app.workers import tasks

    source = inspect.getsource(tasks)
    for name in ("identity_cleanup", "job_cleanup"):
        line = next(line for line in source.splitlines() if f'Job("{name}"' in line)
        assert "timeout=CLEANUP_LIMIT" in line
    assert tasks.CLEANUP_LIMIT <= timedelta(minutes=30)


async def test_a_pass_out_of_budget_records_a_backlog_until_one_finishes(panel_app, superuser_conn) -> None:
    from app.services.ops.schedule import Partial

    db = panel_app.state.db
    results = iter([Partial(5), Partial(3), 0])

    async def pass_() -> int:
        return next(results)

    job = Job(name(), timedelta(seconds=1), pass_)
    assert await Scheduler(db).run_once(job) is True
    first = (await row(superuser_conn, job.name))["backlog_since"]
    assert first is not None
    await superuser_conn.execute("UPDATE scheduled_jobs SET last_started_at = now() - interval '1 minute' WHERE name = $1", job.name)
    assert await Scheduler(db).run_once(job) is True
    assert (await row(superuser_conn, job.name))["backlog_since"] == first  # kept from the first
    await superuser_conn.execute("UPDATE scheduled_jobs SET last_started_at = now() - interval '1 minute' WHERE name = $1", job.name)
    assert await Scheduler(db).run_once(job) is True
    assert (await row(superuser_conn, job.name))["backlog_since"] is None
    states = {s.name: s for s in await job_states(db)}
    metrics.scheduled_jobs([states[job.name]])
    assert f'justbot_scheduled_job_backlog_since_timestamp_seconds{{name="{job.name}"}} 0.0' in metrics.exposition().decode()
