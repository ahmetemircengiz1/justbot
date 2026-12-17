# covers: ING-025, ING-053, ARC-023, ARC-032, SEC-002, SEC-070
"""Panel documents: list and detail with the quality report, a new version, deleting documents
and bots with their stored files, and the orphan sweep (decision record
2026-12-12-belge-silme-ve-depo-temizligi)."""

from __future__ import annotations

import time
import uuid
from datetime import timedelta

import pytest

from app.services.content.storage import sweep_orphans
from tests.test_ingest import ScriptedParser, block, chunks_of, pipeline, run
from tests.test_members import BASE, join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)
from tests.test_sources import PDF, TCKN, headers, new_bot, note, setup, store, upload

pytestmark = [pytest.mark.db, pytest.mark.redis]

PDF_V2 = PDF.replace(b"/Type /Catalog", b"/Type /Catalog /Version 2")


async def _ingested(panel_app, http, clock, superuser_conn, *, blocks=None, meta=None):
    iid, pid, owner, caller, bot = await setup(panel_app, http, clock, superuser_conn)
    response = await upload(http, pid, bot, owner, PDF, "yonetmelik.pdf")
    assert response.status_code == 201, response.text
    document = response.json()["document"]["id"]
    job = await superuser_conn.fetchval("SELECT id FROM jobs WHERE public_id = $1", response.json()["job"]["id"])
    parser = ScriptedParser(blocks) if blocks else ScriptedParser(meta=meta)
    assert await run(panel_app, iid, job, pipeline(panel_app, parser)) == "done"
    return iid, pid, owner, bot, document


async def _new_version(http, pid, bot, document, who, content=PDF_V2, filename="yonetmelik-2026.pdf"):
    return await http.post(
        f"{BASE}/{pid}/bots/{bot}/documents/{document}/versions", content=content, headers=headers(who, filename)
    )


async def test_a_new_version_may_be_as_large_as_a_new_file(panel_app, http, clock, superuser_conn) -> None:
    # #108 review round 5: the version upload had the 1 MiB JSON body limit, not the file limit.
    from app.main import JSON_BODY_LIMIT

    _, pid, owner, bot, document = await _ingested(panel_app, http, clock, superuser_conn)
    big = PDF_V2.replace(b"%%EOF", b"%" + b"x" * (2 * JSON_BODY_LIMIT) + b"\n%%EOF")
    response = await _new_version(http, pid, bot, document, owner, content=big)
    assert response.status_code == 201, response.text
    cap = panel_app.state.settings.upload_max_file_bytes
    over = await http.post(
        f"{BASE}/{pid}/bots/{bot}/documents/{document}/versions",
        content=b"%PDF",
        headers={**headers(owner, "a.pdf"), "content-length": str(cap + 1)},
    )
    assert over.status_code == 413 and over.json()["code"] == "payload_too_large"


async def _run_latest(panel_app, superuser_conn, iid, document, parser=None) -> str | None:
    job = await superuser_conn.fetchval(
        "SELECT j.id FROM jobs j JOIN document_versions v ON v.id = j.document_version_id"
        " JOIN documents d ON d.id = v.document_id WHERE d.public_id = $1 ORDER BY v.version_no DESC, j.created_at DESC LIMIT 1",
        document,
    )
    return await run(panel_app, iid, job, pipeline(panel_app, parser))


# --- list and detail ----------------------------------------------------------------------------


async def test_members_see_documents_with_versions_and_the_quality_report(panel_app, http, clock, superuser_conn) -> None:
    meta = {"pages": 4, "ocr_pages": 1, "tables": 2, "warnings": ["pages_without_text", "poorly_structured"]}
    blocks = [block("MADDE 1 – Kayıt yapılır."), block(f"İletişim {TCKN}")]
    iid, pid, owner, bot, document = await _ingested(panel_app, http, clock, superuser_conn, meta=meta)
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    listed = await req(http, "GET", f"/{pid}/bots/{bot}/documents", viewer)
    assert listed.status_code == 200, listed.text
    [item] = listed.json()["items"]
    assert item["id"] == document and item["content_type"] == "pdf" and item["source_kind"] == "file"
    assert item["source_status"] == "active" and item["searchable_chunks"] == 3 and item["pending_review"] == 0
    current = item["current_version"]
    assert current == item["latest_version"]
    assert (current["version_no"], current["status"], current["current"], current["error"]) == (1, "ready", True, None)
    quality = current["quality"]
    assert (quality["pages"], quality["ocr_pages"], quality["tables"], quality["ocr_ratio"]) == (4, 1, 2, 0.25)
    assert [w["code"] for w in quality["warnings"]] == ["pages_without_text", "poorly_structured"]
    assert all(w["message"] for w in quality["warnings"]) and quality["suggest_restructure"] is True
    detail = await http.get(
        f"{BASE}/{pid}/bots/{bot}/documents/{document}", headers=headers(viewer, None, **{"Accept-Language": "en"})
    )
    assert detail.status_code == 200
    assert [v["version_no"] for v in detail.json()["versions"]] == [1]
    assert "pages" in detail.json()["versions"][0]["quality"]["warnings"][0]["message"].lower()
    # Personal data found in the parsed PDF shows on the version.
    iid2, pid2, owner2, bot2, document2 = await _ingested(panel_app, http, clock, superuser_conn, blocks=blocks)
    shown = (await req(http, "GET", f"/{pid2}/bots/{bot2}/documents/{document2}", owner2)).json()
    assert shown["current_version"]["quality"]["personal_data"]["kinds"] == ["tckn"]


async def test_a_failed_document_shows_its_code_and_the_list_pages(panel_app, http, clock, superuser_conn) -> None:
    from app.services.content.job_states import JobFailure

    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    ids = []
    for n in range(3):
        response = await upload(http, pid, bot, owner, PDF + str(n).encode(), f"belge-{n}.pdf")
        ids.append(response.json()["document"]["id"])
    await _run_latest(panel_app, superuser_conn, iid, ids[0], ScriptedParser(fail=JobFailure("encrypted_pdf")))
    first = await req(http, "GET", f"/{pid}/bots/{bot}/documents?limit=2", owner)
    body = first.json()
    assert [item["id"] for item in body["items"]] == ids[:2] and body["next_cursor"]
    failed = body["items"][0]["current_version"]
    assert failed["status"] == "failed" and failed["error"]["code"] == "encrypted_pdf" and failed["error"]["message"]
    assert body["items"][1]["current_version"]["status"] == "pending"
    rest = await req(http, "GET", f"/{pid}/bots/{bot}/documents?limit=2&cursor={body['next_cursor']}", owner)
    assert [item["id"] for item in rest.json()["items"]] == ids[2:] and rest.json()["next_cursor"] is None
    # Newest first (#108): the panel watches the latest uploads; the cursor is bound to the order.
    top = (await req(http, "GET", f"/{pid}/bots/{bot}/documents?limit=2&order=newest", owner)).json()
    assert [item["id"] for item in top["items"]] == ids[::-1][:2] and top["next_cursor"]
    tail = (await req(http, "GET", f"/{pid}/bots/{bot}/documents?limit=2&order=newest&cursor={top['next_cursor']}", owner)).json()
    assert [item["id"] for item in tail["items"]] == ids[:1] and tail["next_cursor"] is None
    mixed = await req(http, "GET", f"/{pid}/bots/{bot}/documents?order=newest&cursor={body['next_cursor']}", owner)
    assert mixed.status_code == 400
    # A cursor of another bot's list is refused.
    other = await new_bot(http, pid, owner, "Kütüphane")
    assert (await req(http, "GET", f"/{pid}/bots/{other}/documents?cursor={body['next_cursor']}", owner)).status_code == 400


async def test_documents_of_other_bots_or_institutions_are_not_found(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, document = await _ingested(panel_app, http, clock, superuser_conn)
    other_bot = await new_bot(http, pid, owner, "Kütüphane")
    foreign_iid, foreign_pid, foreign_owner, _, foreign_bot = await setup(panel_app, http, clock, superuser_conn)
    for path, who in (
        (f"/{pid}/bots/{other_bot}/documents/{document}", owner),
        (f"/{foreign_pid}/bots/{foreign_bot}/documents/{document}", foreign_owner),
        (f"/{pid}/bots/{bot}/documents/doc_unknown", owner),
    ):
        assert (await req(http, "GET", path, who)).status_code == 404, path
        assert (await req(http, "POST", f"{path}/delete", who)).status_code == 404, path
    assert await superuser_conn.fetchval("SELECT count(*) FROM documents WHERE public_id = $1", document) == 1


# --- a new version ------------------------------------------------------------------------------


async def test_a_new_version_waits_then_takes_over(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, document = await _ingested(panel_app, http, clock, superuser_conn)
    response = await _new_version(http, pid, bot, document, owner)
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["document_id"], body["version_no"], body["content_type"], body["job"]["state"]) == (document, 2, "pdf", "queued")
    detail = (await req(http, "GET", f"/{pid}/bots/{bot}/documents/{document}", owner)).json()
    assert detail["current_version"]["version_no"] == 1 and detail["latest_version"]["version_no"] == 2
    assert detail["searchable_chunks"] == 3  # the old version stays searchable meanwhile
    assert detail["filename"] == "yonetmelik.pdf"  # the name follows the current version
    newer = ScriptedParser([block("MADDE 1 – Yeni metin.", "article")])
    assert await _run_latest(panel_app, superuser_conn, iid, document, newer) == "done"
    detail = (await req(http, "GET", f"/{pid}/bots/{bot}/documents/{document}", owner)).json()
    assert detail["current_version"]["version_no"] == 2 and detail["searchable_chunks"] == 1
    assert [(v["version_no"], v["current"]) for v in detail["versions"]] == [(2, True), (1, False)]
    assert detail["filename"] == "yonetmelik-2026.pdf"
    original = await req(http, "GET", f"/{pid}/bots/{bot}/documents/{document}/original", owner)
    assert original.status_code == 200 and original.content == PDF_V2
    assert 'filename="yonetmelik-2026.pdf"' in original.headers["content-disposition"]
    actions = await superuser_conn.fetch(
        "SELECT action, target FROM audit_log WHERE institution_id = $1 AND action = 'document.version_added'", iid
    )
    assert [(a["action"], a["target"]) for a in actions] == [("document.version_added", document)]


async def test_a_new_version_must_be_new_bytes_of_the_same_type_by_an_editor(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, document = await _ingested(panel_app, http, clock, superuser_conn)
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    keys_before = set(store(panel_app))
    assert (await _new_version(http, pid, bot, document, viewer)).status_code == 403
    mismatch = await _new_version(http, pid, bot, document, owner, "Düz metin duyuru.".encode(), "duyuru.txt")
    assert mismatch.status_code == 409 and mismatch.json()["code"] == "version_type_mismatch"
    same = await _new_version(http, pid, bot, document, owner, PDF, "ayni.pdf")
    assert same.status_code == 409 and same.json()["code"] == "duplicate_document"
    created = await note(http, pid, bot, owner)
    note_document = created.json()["document"]["id"]
    assert (await _new_version(http, pid, bot, note_document, owner, "# Not".encode(), "not.md")).json()["code"] == (
        "version_type_mismatch"
    )
    # Every refused upload left no bytes behind (only the note's own file was added).
    assert len(set(store(panel_app)) - keys_before) == 1


# --- deleting -----------------------------------------------------------------------------------


async def test_deleting_a_document_removes_its_rows_and_files(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, document = await _ingested(panel_app, http, clock, superuser_conn)
    assert (await _new_version(http, pid, bot, document, owner)).status_code == 201
    keys = [
        row["storage_key"]
        for row in await superuser_conn.fetch(
            "SELECT storage_key FROM document_versions v JOIN documents d ON d.id = v.document_id WHERE d.public_id = $1",
            document,
        )
    ]
    assert len(keys) == 2 and all(key in store(panel_app) for key in keys)
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    assert (await req(http, "POST", f"/{pid}/bots/{bot}/documents/{document}/delete", viewer)).status_code == 403
    before = await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot)
    deleted = await req(http, "POST", f"/{pid}/bots/{bot}/documents/{document}/delete", owner)
    assert deleted.status_code == 204, deleted.text
    assert not any(key in store(panel_app) for key in keys)
    for table in ("sources", "documents", "document_versions", "chunks", "jobs"):
        assert await superuser_conn.fetchval(f"SELECT count(*) FROM {table} WHERE institution_id = $1", iid) == 0, table
    assert await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot) == before + 1
    audit = await superuser_conn.fetchrow(
        "SELECT target, metadata FROM audit_log WHERE institution_id = $1 AND action = 'document.deleted'", iid
    )
    assert audit["target"] == document and '"versions": 2' in audit["metadata"]
    assert (await req(http, "POST", f"/{pid}/bots/{bot}/documents/{document}/delete", owner)).status_code == 404


async def test_a_file_whose_delete_fails_is_left_for_the_sweep(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, document = await _ingested(panel_app, http, clock, superuser_conn)
    [key] = [
        r["storage_key"]
        for r in await superuser_conn.fetch(
            "SELECT storage_key FROM document_versions v JOIN documents d ON d.id = v.document_id WHERE d.public_id = $1",
            document,
        )
    ]
    fake = panel_app.state.object_store
    real_delete = fake.delete

    async def broken(*_args):
        raise OSError("disk")

    fake.delete = broken
    try:
        assert (await req(http, "POST", f"/{pid}/bots/{bot}/documents/{document}/delete", owner)).status_code == 204
    finally:
        fake.delete = real_delete
    assert key in store(panel_app)
    fake.written_at[key] = time.time() - 7 * 3600
    assert await sweep_orphans(panel_app.state.db, fake) >= 1
    assert key not in store(panel_app)


async def test_deleting_a_bot_removes_its_stored_files_and_keeps_other_bots(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, bot, document = await _ingested(panel_app, http, clock, superuser_conn)
    assert (await _new_version(http, pid, bot, document, owner)).status_code == 201
    other = await new_bot(http, pid, owner, "Kütüphane")
    kept = await upload(http, pid, other, owner, PDF_V2 + b"k", "kutuphane.pdf")
    kept_key = await superuser_conn.fetchval(
        "SELECT v.storage_key FROM document_versions v JOIN documents d ON d.id = v.document_id WHERE d.public_id = $1",
        kept.json()["document"]["id"],
    )
    keys = [
        r["storage_key"]
        for r in await superuser_conn.fetch(
            "SELECT storage_key FROM document_versions WHERE bot_id = (SELECT id FROM bots WHERE public_id = $1)", bot
        )
    ]
    assert len(keys) == 2
    # The owner just enrolled TOTP, so the step-up is recent.
    deleted = await req(http, "POST", f"/{pid}/bots/{bot}/delete", owner, {"confirm_name": "Öğrenci İşleri"})
    assert deleted.status_code == 204, deleted.text
    assert not any(key in store(panel_app) for key in keys)
    assert kept_key in store(panel_app)


# --- the orphan sweep ---------------------------------------------------------------------------


async def test_the_sweep_removes_only_old_files_no_version_names(panel_app, superuser_conn) -> None:
    from tests.content_seed import seed_content

    fake = panel_app.state.object_store
    iid, _ = await new_institution(superuser_conn)
    other, _ = await new_institution(superuser_conn)
    seeded = await seed_content(superuser_conn, iid, "SW")
    named = await superuser_conn.fetchval("SELECT storage_key FROM document_versions WHERE id = $1", seeded.version)
    old = time.time() - 7 * 3600
    orphan, fresh, foreign = f"{iid}/{uuid.uuid4().hex}", f"{iid}/{uuid.uuid4().hex}", f"{other}/{uuid.uuid4().hex}"
    for key, written in ((named, old), (orphan, old), (fresh, time.time()), (foreign, old)):
        fake.objects[key] = b"x"
        fake.written_at[key] = written
    # The other institution's version names `foreign`'s key only there, so it is an orphan of `other`.
    removed = await sweep_orphans(panel_app.state.db, fake, older_than=timedelta(hours=6))
    assert removed >= 2
    assert named in fake.objects and fresh in fake.objects
    assert orphan not in fake.objects and foreign not in fake.objects


async def test_the_sweep_never_treats_one_institutions_version_as_naming_anothers_file(panel_app, superuser_conn) -> None:
    """A key under institution B that A's version row names (impossible by the FK rules, forced
    here) is still B's orphan: each institution is checked in its own tenant session."""
    from tests.content_seed import seed_content

    fake = panel_app.state.object_store
    a, _ = await new_institution(superuser_conn)
    b, _ = await new_institution(superuser_conn)
    seeded = await seed_content(superuser_conn, a, "SX")
    key = f"{b}/{uuid.uuid4().hex}"
    await superuser_conn.execute("UPDATE document_versions SET storage_key = $2 WHERE id = $1", seeded.version, key)
    fake.objects[key] = b"x"
    fake.written_at[key] = time.time() - 7 * 3600
    await sweep_orphans(panel_app.state.db, fake)
    assert key not in fake.objects
