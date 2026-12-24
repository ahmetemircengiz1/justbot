# covers: ING-060, ING-061, RAG-062, SEC-002
"""Conflicts between passages (#154): found after indexing, listed side by side, decided by an
editor, handed to the answer prompt."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.db import tenant_session
from app.providers.fakes import FakeEmbedding
from app.services.content.conflict_store import open_pairs
from tests.test_ingest import ScriptedParser, block, pipeline, run
from tests.test_members import join, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)
from tests.test_sources import note, setup

pytestmark = [pytest.mark.db, pytest.mark.redis]


@dataclass
class SameTopic(FakeEmbedding):
    """Every text about registration lands on one point, so such passages are nearest neighbours."""

    def vector(self, text: str):
        return super().vector("kayit" if "kay" in text.lower() else text)


async def indexed(panel_app, http, superuser_conn, iid, pid, bot, who, title: str, body: str) -> dict:
    created = await note(http, pid, bot, who, title=title, body_markdown=body)
    assert created.status_code == 201, created.text
    job = await superuser_conn.fetchval("SELECT id FROM jobs WHERE public_id = $1", created.json()["job"]["id"])
    assert await run(panel_app, iid, job, pipeline(panel_app, ScriptedParser([block(title, 'heading', level=1), block(body)]), embedding=SameTopic())) == "done"
    return created.json()


async def listed(http, pid, bot, who, status="open") -> list[dict]:
    response = await req(http, "GET", f"/{pid}/bots/{bot}/conflicts?status={status}", who)
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def test_a_new_passage_that_disagrees_is_recorded_and_decided(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await setup(panel_app, http, clock, superuser_conn, "editor")
    await indexed(panel_app, http, superuser_conn, iid, pid, bot, editor, "Akademik takvim", "Güz dönemi ders kaydı 15 Eylül 2026 tarihinde başlar.")
    assert await listed(http, pid, bot, editor) == []
    later = await indexed(panel_app, http, superuser_conn, iid, pid, bot, editor, "Kayıt duyurusu", "Ders kayıtları 22.09.2026 tarihinde başlayacaktır.")
    # Unrelated passages and the same value written otherwise are not conflicts.
    await indexed(panel_app, http, superuser_conn, iid, pid, bot, editor, "Kayıt hatırlatma", "Ders kaydı 15.09.2026 günü açılır.")

    found = await listed(http, pid, bot, editor)
    assert {(c["kind"], c["topic"], c["a"]["value"], c["b"]["value"]) for c in found} >= {
        ("date", "kayit", "2026-09-15", "2026-09-22")
    } or {(c["kind"], c["topic"], c["b"]["value"], c["a"]["value"]) for c in found} >= {("date", "kayit", "2026-09-15", "2026-09-22")}
    conflict = next(c for c in found if {c["a"]["document_title"], c["b"]["document_title"]} == {"Akademik takvim", "Kayıt duyurusu"})
    assert later["document"]["id"] in {conflict["a"]["document_id"], conflict["b"]["document_id"]}
    assert "22.09.2026" in conflict["a"]["excerpt"] + conflict["b"]["excerpt"]

    # Search is not blocked: every passage stays findable, and the prompt gets the open pair.
    active = await superuser_conn.fetchval("SELECT bool_and(is_active) FROM chunks WHERE institution_id = $1", iid)
    assert active is True
    chunks = [r["id"] for r in await superuser_conn.fetch("SELECT id FROM chunks WHERE institution_id = $1", iid)]
    async with tenant_session(panel_app.state.db, iid) as s:
        assert len(await open_pairs(s, iid, chunks)) == len(found)

    path = f"/{pid}/bots/{bot}/conflicts/{conflict['id']}"
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    assert len(await listed(http, pid, bot, viewer)) == len(found)  # members read
    assert_problem(await req(http, "POST", path, viewer, {"status": "dismissed"}), 403)
    assert_problem(await req(http, "POST", path, editor, {"status": "deleted"}), 422)
    version = await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot)
    decided = await req(http, "POST", path, editor, {"status": "resolved"})
    # Cached answers end: whether they give both values changes (RAG-062).
    assert await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot) == version + 1
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "resolved" and decided.json()["resolved_at"] is not None
    assert conflict["id"] not in {c["id"] for c in await listed(http, pid, bot, editor)}
    assert conflict["id"] in {c["id"] for c in await listed(http, pid, bot, editor, "resolved")}
    async with tenant_session(panel_app.state.db, iid) as s:
        assert len(await open_pairs(s, iid, chunks)) == len(found) - 1
    reopened = (await req(http, "POST", path, editor, {"status": "open"})).json()
    assert (reopened["status"], reopened["resolved_at"]) == ("open", None)
    actions = await superuser_conn.fetch(
        "SELECT action FROM audit_log WHERE institution_id = $1 AND action LIKE 'conflict.%' ORDER BY chain_index", iid
    )
    assert [a["action"] for a in actions] == ["conflict.resolved", "conflict.open"]

    # A passage that leaves search takes its conflicts out of the list.
    await superuser_conn.execute(
        "UPDATE chunks SET is_active = false FROM document_versions v JOIN documents d ON d.id = v.document_id"
        " WHERE chunks.document_version_id = v.id AND d.public_id = $1",
        later["document"]["id"],
    )
    assert conflict["id"] not in {c["id"] for c in await listed(http, pid, bot, editor)}
    # Not listed, so not decided: nothing is written.
    assert_problem(await req(http, "POST", path, editor, {"status": "dismissed"}), 404)
    assert await superuser_conn.fetchval("SELECT status FROM conflicts WHERE public_id = $1", conflict["id"]) == "open"
    assert_problem(await req(http, "POST", f"/{pid}/bots/{bot}/conflicts/cfl_{'x' * 22}", editor, {"status": "open"}), 404)
