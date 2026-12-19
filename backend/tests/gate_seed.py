"""Finished publish-gate runs written straight into the database, for tests of what a run allows
(publishing, an override) without running one."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from app.ids import public_id
from app.services.gate.runner import content_hash, settings_hash
from app.services.gate.verdict import GATE_VERSION


async def seed_gate_run(
    conn: Any,
    bot_public_id: str,
    finished_at: datetime | None,
    *,
    outcome: str | None = "passed",
    content_version: int | None = None,
    gate_version: int = GATE_VERSION,
    job_state: str = "done",
    error_code: str | None = None,
) -> str:
    """A gate job and its run for the bot, of its current content version unless given; returns
    the run's public id. `outcome=None` with `finished_at=None` leaves the run unfinished."""
    bot = await conn.fetchrow(
        "SELECT id, institution_id, content_version, name, topic_profile, languages, settings FROM bots WHERE public_id = $1",
        bot_public_id,
    )
    settings = bot["settings"]
    stamp = settings_hash(bot["name"], bot["topic_profile"], bot["languages"], json.loads(settings) if isinstance(settings, str) else settings)
    shas = await conn.fetch(
        "SELECT content_sha FROM chunks WHERE bot_id = $1 AND is_active"
        " AND (pinned OR expires_at IS NULL OR expires_at > now())",
        bot["id"],
    )
    passages = content_hash([r["content_sha"] for r in shas])
    job_id, run_id, run_public = uuid.uuid4(), uuid.uuid4(), public_id("gate")
    created = finished_at or datetime.now().astimezone()
    await conn.execute(
        "INSERT INTO jobs (id, public_id, institution_id, bot_id, kind, state, error_code, created_at, updated_at)"
        " VALUES ($1, $2, $3, $4, 'gate', $5, $6, $7, $7)",
        job_id,
        public_id("job"),
        bot["institution_id"],
        bot["id"],
        job_state,
        error_code,
        created,
    )
    await conn.execute(
        "INSERT INTO gate_runs (id, public_id, institution_id, bot_id, job_id, content_version, gate_version,"
        " estimate_tokens, tokens_in, tokens_out, outcome, sections, items, created_by, created_at, finished_at,"
        " settings_hash, content_hash)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7, 1000, 10, 5, $8, $9::jsonb, '[]'::jsonb, 'usr_seed', $10, $11, $12, $13)",
        run_id,
        run_public,
        bot["institution_id"],
        bot["id"],
        job_id,
        bot["content_version"] if content_version is None else content_version,
        gate_version,
        outcome,
        json.dumps([{"name": "attacks", "passed": outcome != "failed", "measured": {}, "reasons": []}]),
        created,
        finished_at,
        stamp,
        passages,
    )
    return run_public
