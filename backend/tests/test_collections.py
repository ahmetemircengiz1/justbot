# covers: ING-110, ING-111, ING-112, ARC-024, SEC-002
"""Shared legislation collections (#155): kept by the platform, turned on per bot, read only by
the tenants whose bots turned them on, written by none of them."""

from __future__ import annotations

import asyncpg
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError, ProgrammingError

from app.db import tenant_session
from app.ids import PLATFORM_INSTITUTION_ID
from app.models import BotCollection, Chunk, Document
from app.services.content.collections import CollectionImportError, import_document
from app.services.content.vocabulary import rebuild_vocabulary
from app.services.gate.runner import hashed_passages
from app.services.rag.retrieval import _searchable
from tests.test_ingest import ScriptedParser, block, pipeline, run
from tests.test_members import req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)
from tests.test_sources import PDF, setup

pytestmark = [pytest.mark.db, pytest.mark.redis]

URL = "https://www.mevzuat.gov.tr/kvkk"


async def imported(panel_app, maint_db, superuser_conn, data: bytes = PDF, body: str = "Kişisel veriler hukuka uygun işlenir."):
    done = await import_document(
        maint_db,
        panel_app.state.object_store,
        key="kvkk",
        name="KVKK",
        official_url=URL,
        effective_date=None,
        filename="kvkk.pdf",
        data=data,
        now=panel_app.state.clock(),
    )
    assert done.job_public_id is not None
    job = await superuser_conn.fetchval("SELECT id FROM jobs WHERE public_id = $1", done.job_public_id)
    parser = ScriptedParser([block("KVKK", "heading", level=1), block(body)])
    assert await run(panel_app, PLATFORM_INSTITUTION_ID, job, pipeline(panel_app, parser)) == "done"
    return done


async def visible(panel_app, iid, bot_id) -> tuple[int, int]:
    """(platform chunks the tenant can read, platform chunks its bot searches)."""
    async with tenant_session(panel_app.state.db, iid) as s:
        readable = await s.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.institution_id == PLATFORM_INSTITUTION_ID)
        )
        searched = await s.scalar(
            select(func.count())
            .select_from(Chunk)
            .where(_searchable(iid, bot_id), Chunk.institution_id == PLATFORM_INSTITUTION_ID)
        )
    return readable, searched


async def test_a_collection_is_read_only_by_bots_that_turned_it_on(
    panel_app, http, clock, superuser_conn, maint_db
) -> None:
    iid, pid, owner, editor, bot = await setup(panel_app, http, clock, superuser_conn, "editor")
    other_iid, other_pid, other_owner, _, other_bot = await setup(panel_app, http, clock, superuser_conn)
    bot_id = await superuser_conn.fetchval("SELECT id FROM bots WHERE public_id = $1", bot)
    other_bot_id = await superuser_conn.fetchval("SELECT id FROM bots WHERE public_id = $1", other_bot)
    done = await imported(panel_app, maint_db, superuser_conn)
    path = f"/{pid}/bots/{bot}/collections"

    listed = (await req(http, "GET", path, editor)).json()["items"]
    item = next(c for c in listed if c["id"] == done.collection_public_id)
    assert item["enabled"] is False and item["official_url"] == URL
    assert await visible(panel_app, iid, bot_id) == (0, 0)

    version = await superuser_conn.fetchval("SELECT content_version FROM bots WHERE id = $1", bot_id)
    switched = await req(http, "PUT", f"{path}/{done.collection_public_id}", editor, {"enabled": True})
    assert switched.status_code == 204, switched.text
    # Doing it again changes nothing.
    assert (await req(http, "PUT", f"{path}/{done.collection_public_id}", editor, {"enabled": True})).status_code == 204
    assert await superuser_conn.fetchval("SELECT content_version FROM bots WHERE id = $1", bot_id) == version + 1
    assert await superuser_conn.fetchval(
        "SELECT count(*) FROM audit_log WHERE institution_id = $1 AND action = 'collection.enabled'", iid
    ) == 1
    readable, searched = await visible(panel_app, iid, bot_id)
    assert readable > 0 and searched == readable
    item = next(c for c in (await req(http, "GET", path, editor)).json()["items"] if c["id"] == done.collection_public_id)
    assert item["enabled"] is True and item["documents"] == 1
    # Its words join the bot's vocabulary (typo correction) and its passages the publish gate's
    # content hash.
    assert await rebuild_vocabulary(panel_app.state.db, iid, bot_id)
    assert await superuser_conn.fetchval(
        "SELECT count(*) FROM bot_vocabulary WHERE bot_id = $1 AND term_folded = 'kisisel'", bot_id
    ) == 1
    async with tenant_session(panel_app.state.db, iid) as s:
        assert len((await s.execute(hashed_passages(iid, bot_id))).all()) == readable
    # The other tenant still sees nothing of it.
    assert await visible(panel_app, other_iid, other_bot_id) == (0, 0)

    # A tenant writes no platform row, turns nothing on for another tenant's bot, and cannot
    # raise other tenants' content versions.
    async with tenant_session(panel_app.state.db, iid) as s:
        changed = await s.execute(
            update(Chunk).where(Chunk.institution_id == PLATFORM_INSTITUTION_ID).values(is_active=False)
        )
        assert changed.rowcount == 0
        changed = await s.execute(
            update(Document).where(Document.institution_id == PLATFORM_INSTITUTION_ID).values(title="x")
        )
        assert changed.rowcount == 0
    with pytest.raises(DBAPIError):
        async with tenant_session(panel_app.state.db, iid) as s:
            s.add(BotCollection(institution_id=other_iid, bot_id=other_bot_id, collection_id=await _collection(superuser_conn, done)))
            await s.flush()
    with pytest.raises((DBAPIError, ProgrammingError)):
        async with tenant_session(panel_app.state.db, iid) as s:
            await s.execute(text("SELECT collection_changed(:c)"), {"c": await _collection(superuser_conn, done)})

    # A new version raises the content version of every bot reading it (ING-112).
    version = await superuser_conn.fetchval("SELECT content_version FROM bots WHERE id = $1", bot_id)
    other_version = await superuser_conn.fetchval("SELECT content_version FROM bots WHERE id = $1", other_bot_id)
    again = await imported(panel_app, maint_db, superuser_conn, data=PDF + b"\n% v2\n", body="Kişisel veriler açık rıza ile işlenir.")
    assert again.version_no == 2
    assert await superuser_conn.fetchval("SELECT content_version FROM bots WHERE id = $1", bot_id) > version
    assert await superuser_conn.fetchval("SELECT content_version FROM bots WHERE id = $1", other_bot_id) == other_version

    # An unknown collection or another tenant's bot is 404; off again hides it.
    assert_problem(await req(http, "PUT", f"{path}/col_{'x' * 22}", editor, {"enabled": True}), 404)
    off = await req(http, "PUT", f"{path}/{done.collection_public_id}", editor, {"enabled": False})
    assert off.status_code == 204
    assert await visible(panel_app, iid, bot_id) == (0, 0)
    assert (await req(http, "GET", f"/{other_pid}/bots/{bot}/collections", other_owner)).status_code == 404


async def _collection(superuser_conn: asyncpg.Connection, done) -> object:
    return await superuser_conn.fetchval("SELECT id FROM collections WHERE public_id = $1", done.collection_public_id)


async def test_the_same_bytes_add_no_version_and_bad_input_is_refused(panel_app, maint_db, superuser_conn) -> None:
    done = await imported(panel_app, maint_db, superuser_conn)
    same = await import_document(
        maint_db,
        panel_app.state.object_store,
        key="kvkk",
        name="KVKK",
        official_url=URL,
        effective_date=None,
        filename="kvkk.pdf",
        data=PDF,
        now=panel_app.state.clock(),
    )
    assert same.job_public_id is None and same.document_public_id == done.document_public_id
    for key, url in (("KVKK", URL), ("kvkk", "http://insecure.example")):
        with pytest.raises(CollectionImportError):
            await import_document(
                maint_db,
                panel_app.state.object_store,
                key=key,
                name="KVKK",
                official_url=url,
                effective_date=None,
                filename="kvkk.pdf",
                data=PDF,
                now=panel_app.state.clock(),
            )
