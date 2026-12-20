# covers: ING-100, ING-101, API-005, API-021, SEC-002, SEC-062
"""Content pushed with a `sources:write` key (#150): versions by external id, approval in the
panel, idempotent requests, deletes and job status."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from urllib.parse import quote

import pytest

from tests.test_ingest import pipeline, run
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)
from tests.test_sources import TCKN, limits, new_bot, note, store, upload

pytestmark = [pytest.mark.db, pytest.mark.redis]

NOTE = {"title": "Yaz okulu", "body_markdown": "Başvurular 1 Temmuz'da başlar."}
PAGE = {
    "external_id": "duyuru-42",
    "title": "Burs duyurusu",
    "url": "https://www.ytu.edu.tr/duyuru/42",
    "html": "<html><body><h1>Burs</h1><p>Son gün 5 Mart.</p></body></html>",
}


async def make_key(http, pid, owner, **body) -> str:
    created = await req(http, "POST", f"/{pid}/api-keys", owner, {"name": "CMS", "scopes": ["sources:write"], **body})
    assert created.status_code == 201, created.text
    return created.json()["key"]


async def api(http, method: str, path: str, key: str, body=None, *, content=None, **headers):
    sent = {"Authorization": f"Bearer {key}", **{k.replace("_", "-"): v for k, v in headers.items()}}
    http.cookies.clear()
    if content is not None:
        return await http.request(method, f"/v1{path}", content=content, headers=sent)
    return await http.request(method, f"/v1{path}", json=body, headers=sent)


async def ready(panel_app, http, clock, superuser_conn, **key):
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = await new_bot(http, pid, owner)
    return iid, pid, owner, bot, await make_key(http, pid, owner, **key)


async def put(http, bot, key, external_id="sss-1", **changes):
    return await api(http, "PUT", f"/bots/{bot}/sources/notes/{external_id}", key, {**NOTE, **changes})


async def index(panel_app, superuser_conn, iid, pushed) -> None:
    job = await superuser_conn.fetchval("SELECT id FROM jobs WHERE public_id = $1", pushed["job_id"])
    await run(panel_app, iid, job, pipeline(panel_app))


async def active(conn, pushed) -> dict[int, bool]:
    """version number -> whether any chunk of it can be found"""
    rows = await conn.fetch(
        "SELECT v.version_no, bool_or(c.is_active) AS found FROM chunks c JOIN document_versions v ON v.id = c.document_version_id"
        " JOIN documents d ON d.id = v.document_id WHERE d.public_id = $1 GROUP BY v.version_no",
        pushed["document_id"],
    )
    return {r["version_no"]: r["found"] for r in rows}


async def test_the_first_push_waits_for_approval_and_later_ones_go_live(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, key = await ready(panel_app, http, clock, superuser_conn)
    first = await put(http, bot, key)
    assert first.status_code == 202, first.text
    first = first.json()
    assert (first["outcome"], first["version_no"], first["awaiting_approval"], first["kind"]) == ("created", 1, True, "note")
    await index(panel_app, superuser_conn, iid, first)
    assert await active(superuser_conn, first) == {1: False}
    version = await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot)

    path = f"/{pid}/bots/{bot}/sources/{first['source_id']}/approve"
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    assert_problem(await req(http, "POST", path, viewer), 403)
    assert (await req(http, "POST", path, owner)).status_code == 204
    assert (await req(http, "POST", path, owner)).status_code == 204  # again: nothing changes
    assert await active(superuser_conn, first) == {1: True}
    assert await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot) == version + 1

    second = (await put(http, bot, key, body_markdown="Başvurular 8 Temmuz'da başlar.")).json()
    assert (second["outcome"], second["version_no"], second["awaiting_approval"]) == ("updated", 2, False)
    assert second["source_id"] == first["source_id"] and second["document_id"] == first["document_id"]
    await index(panel_app, superuser_conn, iid, second)
    assert await active(superuser_conn, first) == {1: False, 2: True}
    actions = await superuser_conn.fetch(
        "SELECT action, actor_type FROM audit_log WHERE institution_id = $1 AND action LIKE 'source.%' ORDER BY chain_index", iid
    )
    assert [tuple(a) for a in actions] == [("source.pushed", "api_key"), ("source.approved", "user"), ("source.pushed", "api_key")]


async def test_a_source_approved_before_it_is_indexed_goes_live_when_it_is(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, key = await ready(panel_app, http, clock, superuser_conn)
    pushed = (await put(http, bot, key)).json()
    assert (await req(http, "POST", f"/{pid}/bots/{bot}/sources/{pushed['source_id']}/approve", owner)).status_code == 204
    await index(panel_app, superuser_conn, iid, pushed)
    assert await active(superuser_conn, pushed) == {1: True}


async def test_approval_does_not_let_a_flagged_chunk_in(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, key = await ready(panel_app, http, clock, superuser_conn)
    pushed = (await put(http, bot, key)).json()
    await index(panel_app, superuser_conn, iid, pushed)
    await superuser_conn.execute("UPDATE chunks SET flags = '{instruction}', review_status = 'pending' WHERE institution_id = $1", iid)
    await req(http, "POST", f"/{pid}/bots/{bot}/sources/{pushed['source_id']}/approve", owner)
    assert await active(superuser_conn, pushed) == {1: False}


async def test_a_member_s_own_note_still_goes_live_without_approval(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, _ = await ready(panel_app, http, clock, superuser_conn)
    made = (await note(http, pid, bot, owner)).json()
    pushed = {"job_id": made["job"]["id"], "document_id": made["document"]["id"]}
    await index(panel_app, superuser_conn, iid, pushed)
    assert await active(superuser_conn, pushed) == {1: True}


async def test_pushing_the_latest_version_again_changes_nothing(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    first = (await put(http, bot, key)).json()
    again = await api(http, "POST", f"/bots/{bot}/sources/notes", key, {"external_id": "sss-1", **NOTE})
    assert again.status_code == 200
    assert again.json() == {**first, "outcome": "unchanged"}
    assert len(store(panel_app)) == 1  # the second copy of the bytes is not kept
    assert (await put(http, bot, key, title="Yaz okulu 2026")).json()["version_no"] == 2  # a new title is a change
    assert (await put(http, bot, key)).json()["version_no"] == 3  # and so is going back
    assert await superuser_conn.fetchval("SELECT count(*) FROM sources WHERE institution_id = $1", iid) == 1


async def test_two_pushes_at_once_make_two_versions_of_one_source(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    got = await asyncio.gather(*(put(http, bot, key, body_markdown=f"Metin {n}.") for n in range(4)))
    assert sorted(g.json()["version_no"] for g in got) == [1, 2, 3, 4]
    assert await superuser_conn.fetchval("SELECT count(*) FROM sources WHERE institution_id = $1", iid) == 1


async def test_a_page_carries_its_link_its_date_and_its_expiry(panel_app, http, clock, superuser_conn) -> None:
    _, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    day = clock.now - timedelta(days=3)
    pushed = await api(http, "POST", f"/bots/{bot}/sources/pages", key, {**PAGE, "published_at": day.isoformat()})
    assert pushed.status_code == 202, pushed.text
    assert (pushed.json()["kind"], pushed.json()["content_type"]) == ("push", "html")
    row = await superuser_conn.fetchrow(
        "SELECT d.*, s.tier FROM documents d JOIN sources s ON s.id = d.source_id WHERE d.public_id = $1", pushed.json()["document_id"]
    )
    assert (row["external_url"], row["is_announcement"], row["tier"]) == (PAGE["url"], True, 3)
    assert row["published_at"] == day and row["expires_at"] == day + timedelta(days=180)
    lasting = await api(http, "POST", f"/bots/{bot}/sources/pages", key, {**PAGE, "external_id": "sayfa", "html": None, "text": "Kalıcı sayfa."})
    row = await superuser_conn.fetchrow("SELECT * FROM documents WHERE public_id = $1", lasting.json()["document_id"])
    assert (row["content_type"], row["is_announcement"], row["expires_at"]) == ("txt", False, None)


@pytest.mark.parametrize("change", [
    {"url": "javascript:alert(1)"}, {"url": "https://ytu.edu.tr@phish.example/"}, {"url": "http://10.0.0.1/"},
    {"external_id": "../x"}, {"external_id": "a/b"}, {"external_id": ".gizli"}, {"external_id": "ğ"},
    {"published_at": "1980-01-01T00:00:00Z"}, {"published_at": "9999-12-31T23:59:59-12:00"}, {"html": "a\x00b"}, {"html": "   "},
])
async def test_an_unusable_page_is_refused(panel_app, http, clock, superuser_conn, change) -> None:
    _, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    assert_problem(await api(http, "POST", f"/bots/{bot}/sources/pages", key, {**PAGE, **change}), 400)
    assert store(panel_app) == {}


async def test_a_page_needs_exactly_one_content(panel_app, http, clock, superuser_conn) -> None:
    _, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    for change in ({"text": "x"}, {"html": None}, {"published_at": "2026-01-01T00:00:00"}, {"extra": 1}):
        assert_problem(await api(http, "POST", f"/bots/{bot}/sources/pages", key, {**PAGE, **change}), 422)


async def test_a_file_goes_through_the_upload_checks(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, bot, key = await ready(panel_app, http, clock, superuser_conn)
    path = f"/bots/{bot}/sources/files"
    named = {"X_Filename": quote("yönerge.txt"), "X_External_Id": "yonerge"}
    text = f"Staj yönergesi. {TCKN}".encode()
    sent = await api(http, "POST", path, key, content=text, **named)
    assert sent.status_code == 202, sent.text
    body = sent.json()
    assert (body["kind"], body["title"], body["content_type"]) == ("file", "yönerge", "txt")
    assert [w["kinds"] for w in body["warnings"]] == [["tckn"]]
    assert_problem(await api(http, "POST", path, key, content=b"\x00\x01\x02", **{**named, "X_External_Id": "b"}), 415)
    assert_problem(await api(http, "POST", path, key, content=text, **{**named, "X_External_Id": "c"}), 409)  # the same file
    assert_problem(await upload(http, pid, bot, owner, text), 409)
    assert_problem(await api(http, "POST", path, key, content=text, X_Filename="a.txt"), 422)  # no id
    second = await api(http, "POST", path, key, content=b"Yeni metin.", X_Title=quote("Staj Yönergesi"), **named)
    assert (second.json()["version_no"], second.json()["title"]) == (2, "Staj Yönergesi")
    assert (await api(http, "POST", path, key, content=text, **named)).json()["version_no"] == 3  # an old text may return
    assert_problem(await put(http, bot, key, "yonerge"), 409)  # a file never becomes a note
    limits(panel_app, quota_bytes=10)
    panel_app.state.push._limits = panel_app.state.sources._limits
    assert_problem(await api(http, "POST", path, key, content=b"Baska.", **named), 409)


async def test_an_idempotency_key_answers_a_repeat_with_the_first_answer(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, key = await ready(panel_app, http, clock, superuser_conn)
    path = f"/bots/{bot}/sources/notes/n1"
    first = await api(http, "PUT", path, key, NOTE, Idempotency_Key="r-1")
    await put(http, bot, key, "n1", title="Arada")
    again = await api(http, "PUT", path, key, NOTE, Idempotency_Key="r-1")
    assert (again.status_code, again.json()) == (202, first.json())
    assert again.headers["idempotency-replayed"] == "true" and "idempotency-replayed" not in first.headers
    assert_problem(await api(http, "PUT", path, key, {**NOTE, "title": "Başka"}, Idempotency_Key="r-1"), 422)
    assert_problem(await api(http, "PUT", f"/bots/{bot}/sources/notes/n2", key, NOTE, Idempotency_Key="r-1"), 422)
    assert_problem(await api(http, "PUT", path, key, NOTE, Idempotency_Key="a b"), 400)
    other = await make_key(http, pid, owner)  # another key's headers are its own
    assert (await api(http, "PUT", path, other, {**NOTE, "title": "Başka"}, Idempotency_Key="r-1")).status_code == 202
    assert await superuser_conn.fetchval("SELECT count(*) FROM document_versions WHERE institution_id = $1", iid) == 3


async def test_a_failed_request_can_be_sent_again_with_its_key(panel_app, http, clock, superuser_conn) -> None:
    _, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    path = f"/bots/{bot}/sources/notes/n1"
    bad = {**NOTE, "body_markdown": "<b>x</b>"}
    for _ in range(2):
        assert_problem(await api(http, "PUT", path, key, bad, Idempotency_Key="r-1"), 400)
    assert (await api(http, "PUT", path, key, NOTE, Idempotency_Key="r-1")).status_code == 202


async def test_a_repeat_while_the_first_still_runs_is_refused(panel_app, http, clock, superuser_conn) -> None:
    _, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    object_store, started, go = panel_app.state.object_store, asyncio.Event(), asyncio.Event()
    put_object = object_store.put

    async def slow(*args, **kwargs):
        started.set()
        await go.wait()
        return await put_object(*args, **kwargs)

    object_store.put = slow
    path = f"/bots/{bot}/sources/notes/n1"
    first = asyncio.create_task(api(http, "PUT", path, key, NOTE, Idempotency_Key="r-1"))
    await started.wait()
    busy = await api(http, "PUT", path, key, NOTE, Idempotency_Key="r-1")
    go.set()
    assert_problem(busy, 409)
    assert busy.json()["code"] == "request_in_progress" and busy.headers["retry-after"]
    assert (await first).status_code == 202


async def test_a_key_revoked_while_its_file_streams_writes_nothing(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    principal = await panel_app.state.api_keys.authenticate(key, "198.51.100.20")
    await superuser_conn.execute("UPDATE api_keys SET revoked_at = now() WHERE institution_id = $1", iid)
    from app.errors import ProblemError

    with pytest.raises(ProblemError) as refused:
        await panel_app.state.push.push_note(principal, bot, external_id="n", pinned=False, ip_hash=None, **NOTE)
    assert refused.value.status == 401
    assert store(panel_app) == {}


async def test_a_delete_takes_the_source_its_chunks_and_its_files(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, key = await ready(panel_app, http, clock, superuser_conn)
    pushed = (await put(http, bot, key)).json()
    await index(panel_app, superuser_conn, iid, pushed)
    page = (await api(http, "POST", f"/bots/{bot}/sources/pages", key, PAGE)).json()
    assert_problem(await api(http, "DELETE", f"/bots/{bot}/sources/notes/{PAGE['external_id']}", key), 404)  # not a note
    assert (await api(http, "DELETE", f"/bots/{bot}/sources/notes/sss-1", key)).status_code == 204
    assert_problem(await api(http, "DELETE", f"/bots/{bot}/sources/sss-1", key), 404)
    assert await superuser_conn.fetchval("SELECT count(*) FROM chunks WHERE institution_id = $1", iid) == 0
    assert len(store(panel_app)) == 1
    # The panel's delete takes a pushed page's source with it, so the id is free again.
    assert (await req(http, "POST", f"/{pid}/bots/{bot}/documents/{page['document_id']}/delete", owner)).status_code == 204
    assert (await api(http, "POST", f"/bots/{bot}/sources/pages", key, PAGE)).json()["outcome"] == "created"


async def test_a_key_reaches_only_its_bots_and_its_institution(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, bot, key = await ready(panel_app, http, clock, superuser_conn)
    second = await new_bot(http, pid, owner, "İkinci")
    narrow = await make_key(http, pid, owner, bot_ids=[second])
    _, pid2, owner2, foreign, foreign_key = await ready(panel_app, http, clock, superuser_conn)
    pushed = (await put(http, bot, key)).json()
    for caller in (narrow, foreign_key):
        assert_problem(await put(http, bot, caller), 404)
        assert_problem(await api(http, "POST", f"/bots/{bot}/sources/files", caller, content=b"x", X_Filename="a.txt", X_External_Id="a"), 404)
        assert_problem(await api(http, "DELETE", f"/bots/{bot}/sources/sss-1", caller), 404)
        assert_problem(await api(http, "GET", f"/jobs/{pushed['job_id']}", caller), 404)
    assert_problem(await req(http, "POST", f"/{pid2}/bots/{foreign}/sources/{pushed['source_id']}/approve", owner2), 404)
    chat_only = await make_key(http, pid, owner, scopes=["chat"])
    assert_problem(await put(http, bot, chat_only), 403)
    for allowed in (key, chat_only):  # any scope reads a job
        job = await api(http, "GET", f"/jobs/{pushed['job_id']}", allowed)
        assert (job.status_code, job.json()["state"], job.json()["bot_id"]) == (200, "queued", bot)
    assert "tckn" not in json.dumps(job.json())


async def test_pushes_are_counted_per_key(panel_app, http, clock, superuser_conn) -> None:
    _, _, _, bot, key = await ready(panel_app, http, clock, superuser_conn)
    limits(panel_app, rate_per_minute=1)
    panel_app.state.push._limits = panel_app.state.sources._limits
    assert (await put(http, bot, key)).status_code == 202
    assert_problem(await put(http, bot, key), 429)
