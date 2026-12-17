# covers: ING-041, SEC-002, ARC-030
"""Review queue: flagged chunks wait out of search until an editor decides; the database keeps
the rules for every role (migration 011)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import asyncpg
import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db import tenant_session
from app.models import Chunk
from tests.content_seed import seed_content
from tests.test_members import audit, join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)

pytestmark = pytest.mark.db

VECTOR = "[" + ",".join(["0.0"] * 767 + ["1.0"]) + "]"


async def _flag(conn, chunk, flags=("instruction",), *, embedded: bool = False) -> None:
    """Flag the chunk; `embedded` also embeds it and activates its source, so approval may index it."""
    await conn.execute(
        "UPDATE chunks SET is_active = false, review_status = 'pending', flags = $2 WHERE id = $1", chunk, list(flags)
    )
    if embedded:
        await conn.execute(
            "UPDATE chunks SET embedding = $2::vector, embedding_model = 'gemini-embedding-001@768' WHERE id = $1", chunk, VECTOR
        )
        await conn.execute(
            "UPDATE sources SET status = 'active' WHERE id = (SELECT d.source_id FROM chunks c"
            " JOIN document_versions v ON v.id = c.document_version_id JOIN documents d ON d.id = v.document_id WHERE c.id = $1)",
            chunk,
        )


def _path(pid: str, content, *, version: int = 1, ordinal: int = 0) -> str:
    return f"/{pid}/bots/{content.bot_public}/review-queue/{content.document_public}/versions/{version}/chunks/{ordinal}"


async def test_an_editor_sees_the_flagged_chunk_and_approving_makes_it_searchable(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    content = await seed_content(superuser_conn, iid, "R1")
    await _flag(superuser_conn, content.chunk, ("instruction", "role_tag"), embedded=True)

    listed = await req(http, "GET", f"/{pid}/bots/{content.bot_public}/review-queue", editor)
    assert listed.status_code == 200
    [item] = listed.json()["items"]
    assert item["document_id"] == content.document_public and item["version_no"] == 1 and item["ordinal"] == 0
    assert item["flags"] == ["instruction", "role_tag"] and item["status"] == "pending" and item["searchable"] is False
    assert "R1 canary text" in item["text"]

    approved = await req(http, "POST", _path(pid, content), editor, {"decision": "approve"})
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved" and approved.json()["searchable"] is True
    row = await superuser_conn.fetchrow("SELECT is_active, review_status, flags FROM chunks WHERE id = $1", content.chunk)
    assert (row["is_active"], row["review_status"], row["flags"]) == (True, "approved", ["instruction", "role_tag"])
    assert (await req(http, "GET", f"/{pid}/bots/{content.bot_public}/review-queue", editor)).json()["items"] == []
    done = (await req(http, "GET", f"/{pid}/bots/{content.bot_public}/review-queue?status=approved", editor)).json()
    assert [entry["ordinal"] for entry in done["items"]] == [0]

    rejected = await req(http, "POST", _path(pid, content), editor, {"decision": "reject"})  # a wrong approval is taken back
    assert rejected.json()["status"] == "rejected" and rejected.json()["searchable"] is False
    assert await superuser_conn.fetchval("SELECT is_active FROM chunks WHERE id = $1", content.chunk) is False
    actions = [(action, target) for action, _actor, target in await audit(superuser_conn, iid)]
    assert actions[-2:] == [("chunk.approved", content.document_public), ("chunk.rejected", content.document_public)]


async def test_approval_does_not_make_a_chunk_searchable_before_it_may_be(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    content = await seed_content(superuser_conn, iid, "R2")
    await _flag(superuser_conn, content.chunk)  # not embedded yet
    await superuser_conn.execute("UPDATE sources SET status = 'active' WHERE id = $1", content.source)
    response = await req(http, "POST", _path(pid, content), owner, {"decision": "approve"})
    assert response.json()["status"] == "approved" and response.json()["searchable"] is False

    other = await seed_content(superuser_conn, iid, "R2b")
    await _flag(superuser_conn, other.chunk, embedded=True)
    await superuser_conn.execute("UPDATE chunks SET expires_at = $2 WHERE id = $1", other.chunk, clock.now - timedelta(days=1))
    expired = await req(http, "POST", _path(pid, other), owner, {"decision": "approve"})
    assert expired.json()["searchable"] is False  # an expired announcement stays out (ING-071)

    old = await seed_content(superuser_conn, iid, "R2c")
    await _flag(superuser_conn, old.chunk, embedded=True)
    await superuser_conn.execute("UPDATE documents SET current_version_id = NULL WHERE id = $1", old.document)
    stale = await req(http, "POST", _path(pid, old), owner, {"decision": "approve"})
    assert stale.json()["searchable"] is False  # not the document's current version

    for status in ("disabled", "pending"):
        off = await seed_content(superuser_conn, iid, f"R2{status}")
        await _flag(superuser_conn, off.chunk, embedded=True)
        await superuser_conn.execute("UPDATE sources SET status = $2 WHERE id = $1", off.source, status)
        response = await req(http, "POST", _path(pid, off), owner, {"decision": "approve"})
        assert response.json()["searchable"] is False, status  # its source is not active


async def test_a_repeated_decision_changes_nothing_and_writes_no_audit_row(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    content = await seed_content(superuser_conn, iid, "R3")
    await _flag(superuser_conn, content.chunk)
    for _ in range(2):
        assert (await req(http, "POST", _path(pid, content), editor, {"decision": "reject"})).status_code == 200
    assert [action for action, *_ in await audit(superuser_conn, iid)].count("chunk.rejected") == 1


async def test_viewers_cannot_use_the_queue(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    content = await seed_content(superuser_conn, iid, "R4")
    await _flag(superuser_conn, content.chunk)
    assert (await req(http, "GET", f"/{pid}/bots/{content.bot_public}/review-queue", viewer)).status_code == 403
    assert (await req(http, "POST", _path(pid, content), viewer, {"decision": "approve"})).status_code == 403
    assert await superuser_conn.fetchval("SELECT review_status FROM chunks WHERE id = $1", content.chunk) == "pending"


async def test_a_demoted_editor_is_refused_even_with_a_live_session(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    content = await seed_content(superuser_conn, iid, "R5")
    await _flag(superuser_conn, content.chunk)
    await superuser_conn.execute("UPDATE memberships SET role = 'viewer' WHERE user_id = $1", editor.user_id)
    assert (await req(http, "POST", _path(pid, content), editor, {"decision": "approve"})).status_code == 403


async def test_chunks_of_other_bots_institutions_or_unknown_names_are_not_found(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    mine = await seed_content(superuser_conn, iid, "R6")
    second = await seed_content(superuser_conn, iid, "R6b")
    other_iid, _ = await new_institution(superuser_conn)
    foreign = await seed_content(superuser_conn, other_iid, "R6c")
    for content in (mine, second, foreign):
        await _flag(superuser_conn, content.chunk)
    # Another bot's document under my bot, another institution's bot and document, unknown names.
    crossed = f"/{pid}/bots/{mine.bot_public}/review-queue/{second.document_public}/versions/1/chunks/0"
    assert (await req(http, "POST", crossed, owner, {"decision": "approve"})).status_code == 404
    assert (await req(http, "POST", _path(pid, foreign), owner, {"decision": "approve"})).status_code == 404
    assert (await req(http, "GET", f"/{pid}/bots/{foreign.bot_public}/review-queue", owner)).status_code == 404
    assert (await req(http, "POST", _path(pid, mine, version=2), owner, {"decision": "approve"})).status_code == 404
    assert (await req(http, "POST", _path(pid, mine, ordinal=1), owner, {"decision": "approve"})).status_code == 404
    bad_doc = f"/{pid}/bots/{mine.bot_public}/review-queue/doc_nonsense/versions/1/chunks/0"
    assert (await req(http, "POST", bad_doc, owner, {"decision": "approve"})).status_code == 404
    assert await superuser_conn.fetchval("SELECT review_status FROM chunks WHERE id = $1", foreign.chunk) == "pending"
    listed = (await req(http, "GET", f"/{pid}/bots/{mine.bot_public}/review-queue", owner)).json()["items"]
    assert [item["document_id"] for item in listed] == [mine.document_public]


async def test_an_unflagged_chunk_is_not_reviewed_and_bad_input_is_refused(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    content = await seed_content(superuser_conn, iid, "R7")
    response = await req(http, "POST", _path(pid, content), owner, {"decision": "approve"})
    assert response.status_code == 409 and response.json()["code"] == "not_in_review"
    for body in ({"decision": "maybe"}, {}, {"decision": "approve", "extra": 1}):
        assert (await req(http, "POST", _path(pid, content), owner, body)).status_code == 422
    base = f"/{pid}/bots/{content.bot_public}/review-queue"
    assert (await req(http, "GET", f"{base}?status=none", owner)).status_code == 422
    assert (await req(http, "GET", f"{base}?cursor=forged", owner)).status_code == 400
    assert (await req(http, "POST", _path(pid, content, version=0), owner, {"decision": "approve"})).status_code == 422


async def test_the_queue_pages_and_a_cursor_cannot_be_replayed_under_another_status(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    content = await seed_content(superuser_conn, iid, "R8")
    for ordinal in range(1, 4):
        await superuser_conn.execute(
            "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, text, text_folded, token_count,"
            " content_sha, tier, flags, review_status) SELECT gen_random_uuid(), institution_id, bot_id, document_version_id,"
            " $2, 'flagged', 'flagged', 1, content_sha, tier, '{repetition}', 'pending' FROM chunks WHERE id = $1",
            content.chunk, ordinal,
        )
    base = f"/{pid}/bots/{content.bot_public}/review-queue"
    first = (await req(http, "GET", f"{base}?limit=2", editor)).json()
    second = (await req(http, "GET", f"{base}?limit=2&cursor={first['next_cursor']}", editor)).json()
    assert len(first["items"]) == 2 and len(second["items"]) == 1 and second["next_cursor"] is None
    assert sorted(item["ordinal"] for item in first["items"] + second["items"]) == [1, 2, 3]
    replay = await req(http, "GET", f"{base}?status=approved&cursor={first['next_cursor']}", editor)
    assert replay.status_code == 400
    # Newest first (#108): the same queue reversed, its cursor bound to the order.
    oldest = [(item["ordinal"], item["created_at"]) for item in first["items"] + second["items"]]
    top = (await req(http, "GET", f"{base}?limit=2&order=newest", editor)).json()
    rest = (await req(http, "GET", f"{base}?limit=2&order=newest&cursor={top['next_cursor']}", editor)).json()
    assert [(item["ordinal"], item["created_at"]) for item in top["items"] + rest["items"]] == oldest[::-1]
    assert rest["next_cursor"] is None
    assert (await req(http, "GET", f"{base}?order=newest&cursor={first['next_cursor']}", editor)).status_code == 400
    assert (await req(http, "GET", f"{base}?order=latest", editor)).status_code == 422


# --- the database keeps the rules for every role -------------------------------------------------------------


async def test_unknown_flags_and_unreviewed_flagged_chunks_are_refused(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "R9")
    with pytest.raises(IntegrityError, match="ck_chunks_flags"):
        async with tenant_session(app_db, iid) as s:
            await s.execute(update(Chunk).where(Chunk.id == content.chunk).values(flags=["nonsense"], review_status="pending", is_active=False))
    # The check holds on its own too: with the trigger switched off (inside a rolled-back transaction).
    with pytest.raises(asyncpg.CheckViolationError, match="flagged_reviewed"):
        async with superuser_conn.transaction():
            await superuser_conn.execute("ALTER TABLE chunks DISABLE TRIGGER chunks_review")
            await superuser_conn.execute(
                "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, text, text_folded, token_count,"
                " content_sha, tier, flags) SELECT gen_random_uuid(), institution_id, bot_id, document_version_id, 7, 't', 't',"
                " 1, content_sha, tier, '{instruction}' FROM chunks WHERE id = $1",
                content.chunk,
            )
    assert await superuser_conn.fetchval(
        "SELECT tgenabled::text FROM pg_trigger WHERE tgname = 'chunks_review'"
    ) == "O"
    with pytest.raises(DBAPIError, match="must wait for review"):
        async with tenant_session(app_db, iid) as s:
            await s.execute(update(Chunk).where(Chunk.id == content.chunk).values(flags=["instruction"], is_active=False))


@pytest.mark.parametrize(
    ("label", "values"),
    [
        ("flags removed", {"flags": []}),
        ("flags swapped", {"flags": ["repetition"]}),
        ("unreviewed again", {"review_status": "none"}),
        ("new flag stays approved", {"flags": ["instruction", "repetition"], "review_status": "approved"}),
    ],
)
async def test_a_review_cannot_be_undone_behind_the_queue(app_db, superuser_conn, label, values) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "R10")
    await _flag(superuser_conn, content.chunk)
    await superuser_conn.execute("UPDATE chunks SET review_status = 'approved' WHERE id = $1", content.chunk)
    with pytest.raises(DBAPIError):
        async with tenant_session(app_db, iid) as s:
            await s.execute(update(Chunk).where(Chunk.id == content.chunk).values(**values))
    with pytest.raises(Exception):  # the owner role too: the trigger binds everyone
        await superuser_conn.execute("UPDATE chunks SET flags = '{}' WHERE id = $1", content.chunk)


@pytest.mark.parametrize(
    ("status", "active"), [("approved", False), ("approved", True), ("rejected", False), ("none", False), ("pending", True)]
)
async def test_a_chunk_stored_with_flags_starts_pending_and_inactive(app_db, superuser_conn, status, active) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "R12")
    insert = text(
        "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, text, text_folded, token_count,"
        " content_sha, tier, flags, review_status, is_active) SELECT gen_random_uuid(), institution_id, bot_id,"
        " document_version_id, 5, 't', 't', 1, content_sha, tier, '{instruction}', :status, :active FROM chunks WHERE id = :id"
    )
    with pytest.raises(DBAPIError):  # a copied approval does not carry over, nor can it start searchable
        async with tenant_session(app_db, iid) as s:
            await s.execute(insert, {"id": content.chunk, "status": status, "active": active})
    async with tenant_session(app_db, iid) as s:
        await s.execute(insert, {"id": content.chunk, "status": "pending", "active": False})


async def test_a_new_flag_on_an_approved_chunk_sends_it_back_to_the_queue(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "R11")
    await _flag(superuser_conn, content.chunk)
    await superuser_conn.execute("UPDATE chunks SET review_status = 'approved' WHERE id = $1", content.chunk)
    async with tenant_session(app_db, iid) as s:
        await s.execute(
            update(Chunk).where(Chunk.id == content.chunk).values(flags=["instruction", "repetition"], review_status="pending", is_active=False)
        )
    assert await superuser_conn.fetchval("SELECT review_status FROM chunks WHERE id = $1", content.chunk) == "pending"


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE documents SET current_version_id = NULL WHERE id = $1",  # a new version promoted meanwhile
        "UPDATE sources SET status = 'disabled' WHERE id = (SELECT source_id FROM documents WHERE id = $1)",
    ],
)
async def test_an_approval_waits_for_a_concurrent_change_and_sees_it(panel_app, http, clock, superuser_conn, change) -> None:
    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    content = await seed_content(superuser_conn, iid, "R13")
    await _flag(superuser_conn, content.chunk, embedded=True)
    transaction = superuser_conn.transaction()
    await transaction.start()
    try:
        await superuser_conn.execute(change, content.document)
        decision = asyncio.create_task(req(http, "POST", _path(pid, content), editor, {"decision": "approve"}))
        await asyncio.sleep(0.5)
        assert not decision.done()  # held by the row lock, not decided on what it read before
    finally:
        await transaction.commit()
    response = await decision
    assert response.status_code == 200 and response.json()["searchable"] is False
    assert await superuser_conn.fetchval("SELECT is_active FROM chunks WHERE id = $1", content.chunk) is False


async def test_a_decision_waiting_for_the_document_holds_no_chunk_lock(panel_app, http, clock, superuser_conn, pg) -> None:
    """Indexing locks the document and then the chunks; a decision waiting on the document must not
    already hold its chunk, or the two deadlock."""
    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    content = await seed_content(superuser_conn, iid, "R14")
    await _flag(superuser_conn, content.chunk, embedded=True)
    other = await asyncpg.connect(database=pg.name, **pg.superuser)
    transaction = superuser_conn.transaction()
    await transaction.start()
    try:
        await superuser_conn.execute("SELECT id FROM documents WHERE id = $1 FOR UPDATE", content.document)
        decision = asyncio.create_task(req(http, "POST", _path(pid, content), editor, {"decision": "approve"}))
        await asyncio.sleep(0.5)
        assert not decision.done()
        async with other.transaction():
            # NOWAIT: an error here would mean the waiting decision already holds the chunk.
            assert await other.fetchval("SELECT id FROM chunks WHERE id = $1 FOR UPDATE NOWAIT", content.chunk) == content.chunk
    finally:
        await transaction.commit()
        await other.close()
    assert (await decision).status_code == 200
