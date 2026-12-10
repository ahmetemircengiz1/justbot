# covers: ARC-011, ING-120, API-006, SEC-002
"""Ingestion jobs: the state machine (code and database), the runner's claim, lease, retries and
recovery, and the panel's job status endpoints."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import timedelta

import asyncpg
import pytest

from app.db import tenant_session
from app.i18n.messages import JOB_MESSAGES
from app.models.content import JOB_ERROR_CODES, JOB_KINDS, JOB_STATES
from app.services.content.job_states import FINAL, PATHS, JobFailure, LeaseLost, can_move, stages
from app.services.content.jobs import JobRunner, RunPolicy, StageContext, create_job, recover_jobs
from tests.content_seed import seed_content
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    FrozenClock,
    clock,
    http,
    panel_app,
)

POLICY = RunPolicy(lease=timedelta(minutes=5), max_attempts=3, retry_base=timedelta(seconds=30))


# --- the state machine ------------------------------------------------------------------------------------


def test_each_kind_walks_its_path_and_may_fail_or_restart_from_any_unfinished_state() -> None:
    assert can_move("ingest", "queued", "sniffing") and can_move("ingest", "indexing", "done")
    assert not can_move("ingest", "queued", "parsing")  # no skipping
    assert not can_move("ingest", "parsing", "sniffing")  # no going back, except to queued
    assert can_move("ingest", "embedding", "queued") and not can_move("ingest", "queued", "queued")
    assert can_move("reembed", "queued", "embedding") and not can_move("reembed", "queued", "sniffing")
    assert can_move("delete", "queued", "indexing") and not can_move("delete", "queued", "done")
    for kind, path in PATHS.items():
        for state in path:
            assert can_move(kind, state, "failed") == (state not in FINAL)
        for final in FINAL:
            assert not any(can_move(kind, final, target) for target in JOB_STATES)
    assert stages("ingest") == ("sniffing", "parsing", "chunking", "scanning", "embedding", "indexing")


def test_failures_use_known_codes_and_warnings_are_not_failures() -> None:
    assert JobFailure("encrypted_pdf").code == "encrypted_pdf"
    for code in ("injection_flagged", "boom", ""):
        with pytest.raises(ValueError):
            JobFailure(code)


def test_every_job_code_has_turkish_and_english_text_without_internal_detail() -> None:
    assert set(JOB_MESSAGES) == set(JOB_ERROR_CODES)
    for code, texts in JOB_MESSAGES.items():
        assert set(texts) == {"tr", "en"} and all(t.strip() for t in texts.values()), code
        for t in texts.values():
            lowered = t.lower()
            assert not any(word in lowered for word in ("traceback", ".py", "/", "\\", "exception", "pdfminer", "tesseract", "errno"))


def test_backoff_doubles_and_is_capped() -> None:
    assert [POLICY.backoff(n).total_seconds() for n in (1, 2, 3)] == [30, 60, 120]
    assert POLICY.backoff(40) == timedelta(hours=1)


def test_a_handler_for_a_state_that_is_not_a_stage_is_refused(app_db) -> None:
    for key in (("ingest", "queued"), ("ingest", "done"), ("reembed", "parsing"), ("bogus", "parsing")):
        with pytest.raises(ValueError):
            JobRunner(app_db, FrozenClock(), {key: _noop}, POLICY)


async def _noop(ctx: StageContext) -> None:
    return None


@pytest.mark.db
async def test_the_database_enforces_the_same_transition_table(superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Trig")
    mismatches = []
    for kind in JOB_KINDS:
        for current in JOB_STATES:
            for target in JOB_STATES:
                if current == target:
                    continue
                job = uuid.uuid4()
                await superuser_conn.execute(
                    "INSERT INTO jobs (id, public_id, institution_id, bot_id, kind, state, error_code)"
                    " VALUES ($1, $2, $3, $4, $5, $6, $7)",
                    job, "job_" + job.hex[:22], iid, content.bot, kind, current,
                    "internal" if current == "failed" else None,
                )
                try:
                    await superuser_conn.execute(
                        "UPDATE jobs SET state = $2, error_code = $3 WHERE id = $1",
                        job, target, "internal" if target == "failed" else None,
                    )
                    allowed = True
                except asyncpg.CheckViolationError as error:
                    assert "job state change not allowed" in str(error), error
                    allowed = False
                if allowed != can_move(kind, current, target):
                    mismatches.append((kind, current, target, allowed))
    assert mismatches == []


# --- the runner ----------------------------------------------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def handlers(self, kind: str = "ingest", **overrides):
        result = {}
        for stage in stages(kind):
            result[(kind, stage)] = overrides.get(stage) or self._record(stage)
        return result

    def _record(self, stage: str):
        async def handler(ctx: StageContext) -> None:
            self.calls.append((stage, ctx.attempt))

        return handler


class Queue:
    def __init__(self) -> None:
        self.sent: list[tuple[uuid.UUID, uuid.UUID]] = []

    async def enqueue(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> None:
        self.sent.append((institution_id, job_id))


async def new_job(app_db, superuser_conn, clock, kind: str = "ingest") -> tuple[uuid.UUID, uuid.UUID]:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Run")
    async with tenant_session(app_db, iid) as s:
        job, _ = await create_job(
            s, institution_id=iid, bot_id=content.bot, kind=kind, document_version_id=content.version,
            created_by=None, now=clock(),
        )
    return iid, job


async def job_row(superuser_conn, job: uuid.UUID):
    return await superuser_conn.fetchrow(
        "SELECT state, error_code, attempts, locked_until, finished_at, progress FROM jobs WHERE id = $1", job
    )


@pytest.mark.db
async def test_a_job_runs_every_stage_in_order_and_finishes(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    recorder = Recorder()

    async def scanning(ctx: StageContext) -> None:
        recorder.calls.append(("scanning", ctx.attempt))
        await ctx.report(pages=3, chunks=12)
        await ctx.report(chunks=14)
        await ctx.flag("injection_flagged")

    runner = JobRunner(app_db, clock, recorder.handlers(scanning=scanning), POLICY)
    assert await runner.run(iid, job) == "done"
    assert [stage for stage, _ in recorder.calls] == list(stages("ingest"))
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["error_code"], row["attempts"], row["locked_until"]) == ("done", "injection_flagged", 1, None)
    assert row["finished_at"] == clock() and json.loads(row["progress"]) == {"pages": 3, "chunks": 14}
    # A second delivery of the same message finds a finished job and does nothing.
    assert await runner.run(iid, job) is None
    assert len(recorder.calls) == len(stages("ingest"))


@pytest.mark.db
async def test_progress_and_warnings_take_only_safe_values(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    seen: list[type[BaseException]] = []

    async def sniffing(ctx: StageContext) -> None:
        for call in (
            lambda: ctx.report(**{"a/b": 1}),
            lambda: ctx.report(pages=-1),
            lambda: ctx.report(pages=True),
            lambda: ctx.report(pages="3"),
            lambda: ctx.flag("encrypted_pdf"),
        ):
            with pytest.raises(ValueError) as caught:
                await call()
            seen.append(caught.type)

    runner = JobRunner(app_db, clock, Recorder().handlers(sniffing=sniffing), POLICY)
    assert await runner.run(iid, job) == "done"
    assert len(seen) == 5


@pytest.mark.db
async def test_a_stage_failure_fails_the_job_with_its_code(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)

    async def parsing(ctx: StageContext) -> None:
        raise JobFailure("encrypted_pdf")

    recorder = Recorder()
    runner = JobRunner(app_db, clock, recorder.handlers(parsing=parsing), POLICY)
    assert await runner.run(iid, job) == "failed"
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["error_code"], row["locked_until"]) == ("failed", "encrypted_pdf", None)
    assert [stage for stage, _ in recorder.calls] == ["sniffing"]


@pytest.mark.db
async def test_a_missing_stage_fails_with_internal(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    handlers = Recorder().handlers()
    del handlers[("ingest", "chunking")]
    assert await JobRunner(app_db, clock, handlers, POLICY).run(iid, job) == "failed"
    assert (await job_row(superuser_conn, job))["error_code"] == "internal"


@pytest.mark.db
async def test_unexpected_errors_are_retried_with_backoff_then_fail(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    calls: list[int] = []

    async def chunking(ctx: StageContext) -> None:
        calls.append(ctx.attempt)
        raise RuntimeError("/srv/secret/path.pdf exploded")

    runner = JobRunner(app_db, clock, Recorder().handlers(chunking=chunking), POLICY)
    assert await runner.run(iid, job) == "queued"
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["error_code"], row["attempts"]) == ("queued", None, 1)
    assert row["locked_until"] == clock() + timedelta(seconds=30)
    assert await runner.run(iid, job) is None  # still waiting out the backoff
    clock.advance(timedelta(seconds=30))
    assert await runner.run(iid, job) == "queued"
    assert (await job_row(superuser_conn, job))["locked_until"] == clock() + timedelta(seconds=60)
    clock.advance(timedelta(seconds=60))
    assert await runner.run(iid, job) == "failed"  # the third and last attempt
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["error_code"], row["attempts"]) == ("failed", "internal", 3)
    assert calls == [1, 2, 3]


@pytest.mark.db
async def test_concurrent_deliveries_run_the_job_once(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    started, release = asyncio.Event(), asyncio.Event()
    runs: list[int] = []

    async def sniffing(ctx: StageContext) -> None:
        runs.append(ctx.attempt)
        started.set()
        await release.wait()

    runner = JobRunner(app_db, clock, Recorder().handlers(sniffing=sniffing), POLICY)
    first = asyncio.create_task(runner.run(iid, job))
    await started.wait()
    assert await asyncio.gather(*(runner.run(iid, job) for _ in range(3))) == [None, None, None]
    release.set()
    assert await first == "done"
    assert runs == [1]


@pytest.mark.db
async def test_a_worker_that_lost_its_lease_stops_writing(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    later = Recorder()

    async def sniffing(ctx: StageContext) -> None:
        # Meanwhile the lease ran out and another worker claimed the job (attempt 2).
        clock.advance(POLICY.lease + timedelta(seconds=1))
        other = JobRunner(app_db, clock, later.handlers(), POLICY)
        assert await other.run(iid, job) == "done"

    stale = JobRunner(app_db, clock, Recorder().handlers(sniffing=sniffing), POLICY)
    assert await stale.run(iid, job) is None
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["attempts"]) == ("done", 2)
    assert {attempt for _, attempt in later.calls} == {2}


@pytest.mark.db
async def test_writes_of_a_replaced_worker_are_refused_even_under_a_live_lease(app_db, superuser_conn) -> None:
    # The new claim holds a live lease, so only the attempt number tells the two workers apart.
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    refused: list[str] = []

    async def sniffing(ctx: StageContext) -> None:
        clock.advance(POLICY.lease + timedelta(seconds=1))
        assert await JobRunner(app_db, clock, {}, POLICY)._claim(iid, job) is not None
        for name, write in (("report", ctx.report(pages=1)), ("flag", ctx.flag("injection_flagged"))):
            try:
                await write
            except LeaseLost:
                refused.append(name)

    assert await JobRunner(app_db, clock, Recorder().handlers(sniffing=sniffing), POLICY).run(iid, job) is None
    assert refused == ["report", "flag"]
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["attempts"], row["error_code"], json.loads(row["progress"])) == ("queued", 2, None, {})


@pytest.mark.db
async def test_the_lease_is_renewed_while_a_long_stage_works(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    policy = RunPolicy(lease=timedelta(seconds=0.3), max_attempts=3, retry_base=timedelta(seconds=30))

    async def parsing(ctx: StageContext) -> None:
        clock.advance(timedelta(seconds=0.2))
        await asyncio.sleep(0.25)  # one renewal (every 0.1 s) writes now + lease
        clock.advance(timedelta(seconds=0.2))  # past the first lease, inside the renewed one

    runner = JobRunner(app_db, clock, Recorder().handlers(parsing=parsing), policy)
    assert await runner.run(iid, job) == "done"


@pytest.mark.db
async def test_a_lost_lease_cancels_the_running_stage(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    policy = RunPolicy(lease=timedelta(seconds=0.3), max_attempts=3, retry_base=timedelta(seconds=30))
    finished = []

    async def parsing(ctx: StageContext) -> None:
        clock.advance(timedelta(minutes=1))  # the renewal will find the lease gone
        await asyncio.sleep(5)
        finished.append(True)

    runner = JobRunner(app_db, clock, Recorder().handlers(parsing=parsing), policy)
    assert await asyncio.wait_for(runner.run(iid, job), timeout=3) is None
    assert finished == []


@pytest.mark.db
async def test_recovery_requeues_crashed_and_forgotten_jobs_only(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    idle = timedelta(minutes=2)
    crashed_iid, crashed = await new_job(app_db, superuser_conn, clock)
    forgotten_iid, forgotten = await new_job(app_db, superuser_conn, clock)
    runner = JobRunner(app_db, clock, Recorder().handlers(), POLICY)
    assert await runner._claim(crashed_iid, crashed) is not None  # then the worker died

    queue = Queue()
    await recover_jobs(app_db, clock, queue, idle=idle)
    assert {(crashed_iid, crashed), (forgotten_iid, forgotten)}.isdisjoint(queue.sent)

    clock.advance(idle)
    queue = Queue()
    await recover_jobs(app_db, clock, queue, idle=idle, limit=1000)
    assert (forgotten_iid, forgotten) in queue.sent and (crashed_iid, crashed) not in queue.sent

    clock.advance(POLICY.lease)
    queue = Queue()
    await recover_jobs(app_db, clock, queue, idle=idle, limit=1000)
    assert {(crashed_iid, crashed), (forgotten_iid, forgotten)} <= set(queue.sent)
    assert await runner.run(crashed_iid, crashed) == "done"
    assert (await job_row(superuser_conn, crashed))["attempts"] == 2
    queue = Queue()
    await recover_jobs(app_db, clock, queue, idle=idle, limit=1000)
    assert (crashed_iid, crashed) not in queue.sent  # finished jobs are never due


@pytest.mark.db
async def test_the_recovery_lookup_returns_only_identifiers(app_db, superuser_conn) -> None:
    from sqlalchemy import text

    from app.db import unscoped_session

    clock = FrozenClock()
    await new_job(app_db, superuser_conn, clock)
    async with unscoped_session(app_db) as s:
        result = await s.execute(
            text("SELECT * FROM jobs_due(:now, :now, 5000)"), {"now": clock() + timedelta(days=1)}
        )
        rows = result.mappings().all()
        assert (await s.execute(text("SELECT count(*) FROM jobs_due(:now, :now, -5)"), {"now": clock()})).scalar() == 0
    assert rows and set(rows[0].keys()) == {"job_id", "institution_id"}
    assert len(rows) <= 1000  # the lookup caps its own page


@pytest.mark.db
async def test_a_job_out_of_attempts_fails_at_its_next_claim(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    iid, job = await new_job(app_db, superuser_conn, clock)
    await superuser_conn.execute("UPDATE jobs SET attempts = 3 WHERE id = $1", job)
    recorder = Recorder()
    assert await JobRunner(app_db, clock, recorder.handlers(), POLICY).run(iid, job) is None
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["error_code"], row["finished_at"]) == ("failed", "internal", clock())
    assert recorder.calls == []


@pytest.mark.db
async def test_a_job_is_claimed_only_in_its_own_institution(app_db, superuser_conn) -> None:
    clock = FrozenClock()
    _, job = await new_job(app_db, superuser_conn, clock)
    other, _ = await new_institution(superuser_conn)
    recorder = Recorder()
    assert await JobRunner(app_db, clock, recorder.handlers(), POLICY).run(other, job) is None
    assert (await job_row(superuser_conn, job))["attempts"] == 0 and recorder.calls == []


# --- panel -----------------------------------------------------------------------------------------------------


BASE_JOBS = "/{pid}/jobs"


async def panel_job(superuser_conn, iid: uuid.UUID, content, *, state: str, error_code: str | None, progress: dict) -> str:
    job = uuid.uuid4()
    public = "job_" + job.hex[:22]
    await superuser_conn.execute(
        "INSERT INTO jobs (id, public_id, institution_id, bot_id, document_version_id, kind, state, error_code, progress)"
        " VALUES ($1, $2, $3, $4, $5, 'ingest', $6, $7, $8::jsonb)",
        job, public, iid, content.bot, content.version, state, error_code, json.dumps(progress),
    )
    return public


@pytest.mark.db
@pytest.mark.redis
async def test_members_read_job_status_in_their_language(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    content = await seed_content(superuser_conn, iid, "Panel")
    failed = await panel_job(
        superuser_conn, iid, content, state="failed", error_code="encrypted_pdf",
        progress={"pages": 4, "nested": {"x": 1}, "text": "secret", "flag": True, "bad key": 1},
    )
    running = await panel_job(superuser_conn, iid, content, state="parsing", error_code=None, progress={})

    response = await req(http, "GET", f"/{pid}/jobs/{failed}", viewer)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "failed" and body["bot_id"] == content.bot_public and body["document_id"]
    assert body["error"] == {"code": "encrypted_pdf", "message": JOB_MESSAGES["encrypted_pdf"]["tr"], "warning": False}
    assert body["progress"] == {"pages": 4}

    english = await http.get(
        f"/admin/api/institutions/{pid}/jobs/{failed}",
        headers={**_headers(viewer), "accept-language": "en-GB,en;q=0.9"},
    )
    assert english.json()["error"]["message"] == JOB_MESSAGES["encrypted_pdf"]["en"]

    listed = await req(http, "GET", f"/{pid}/jobs?state=parsing", viewer)
    assert [j["id"] for j in listed.json()["items"]] == [running]
    by_bot = await req(http, "GET", f"/{pid}/jobs?bot_id={content.bot_public}&limit=1", viewer)
    page = by_bot.json()
    assert len(page["items"]) == 1 and page["next_cursor"]
    # A cursor is bound to its filters.
    replayed = await req(http, "GET", f"/{pid}/jobs?state=parsing&cursor={page['next_cursor']}", viewer)
    assert replayed.status_code == 400
    assert (await req(http, "GET", f"/{pid}/jobs?state=nope", viewer)).status_code == 422


@pytest.mark.db
@pytest.mark.redis
async def test_jobs_of_another_institution_or_bot_are_not_found(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    other_iid, _ = await new_institution(superuser_conn)
    other = await seed_content(superuser_conn, other_iid, "Other")
    foreign = await panel_job(superuser_conn, other_iid, other, state="done", error_code=None, progress={})
    assert (await req(http, "GET", f"/{pid}/jobs/{foreign}", owner)).status_code == 404
    assert (await req(http, "GET", f"/{pid}/jobs/bot_{'0' * 22}", owner)).status_code == 404
    assert (await req(http, "GET", f"/{pid}/jobs?bot_id={other.bot_public}", owner)).status_code == 404
    assert (await req(http, "GET", f"/{pid}/jobs?bot_id=nonsense", owner)).status_code == 404


def _headers(who) -> dict[str, str]:
    from tests.test_panel_sessions import CSRF, cookies

    return {**CSRF, **cookies(access=who.access)}
