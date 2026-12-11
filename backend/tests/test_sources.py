# covers: ING-010, ING-011, ING-054, SEC-002, SEC-070, SEC-071, SEC-072, API-003
"""Panel sources: streaming uploads after the role check, byte sniffing, quota, notes, and
attachment-only downloads (Spec 02 §2, Spec 04 §9)."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from urllib.parse import quote

import httpx
import pytest

from app.errors import ProblemError
from app.services.identity.members import TenantPrincipal
from tests.content_seed import seed_content
from tests.test_members import BASE, Member, join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)
from tests.upload_fixtures import docx

pytestmark = [pytest.mark.db, pytest.mark.redis]

TCKN = "10000000146"
PDF = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"


def headers(who: Member | None, filename: str | None = "duyuru.txt", **extra: str) -> dict[str, str]:
    out = {**CSRF, **extra}
    if who is not None:
        out.update(cookies(access=who.access))
    if filename is not None:
        out["X-Filename"] = quote(filename, safe="")
    return out


async def upload(http, pid: str, bot: str, who: Member | None, content, filename: str | None = "duyuru.txt", **extra):
    if who is None:
        http.cookies.clear()  # the client keeps the cookies of earlier logins
    return await http.post(
        f"{BASE}/{pid}/bots/{bot}/sources/files", content=content, headers=headers(who, filename, **extra)
    )


async def note(http, pid: str, bot: str, who: Member, **body) -> httpx.Response:
    payload = {"title": "Yaz okulu", "body_markdown": "# Yaz okulu\n\nBaşvurular **1 Temmuz**'da başlar.", **body}
    return await req(http, "POST", f"/{pid}/bots/{bot}/sources/notes", who, payload)


async def new_bot(http, pid: str, owner: Member, name: str = "Öğrenci İşleri") -> str:
    created = await req(http, "POST", f"/{pid}/bots", owner, {"name": name})
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def setup(panel_app, http, clock, superuser_conn, role: str = "owner"):
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    caller = owner if role == "owner" else await join(panel_app, http, clock, superuser_conn, iid, role)
    bot = await new_bot(http, pid, owner)
    return iid, pid, owner, caller, bot


def store(panel_app) -> dict[str, bytes]:
    return panel_app.state.object_store.objects


def limits(panel_app, **changes) -> None:
    service = panel_app.state.sources
    service._limits = dataclasses.replace(service._limits, **changes)


class Watched:
    """An upload body that records whether anyone read it."""

    def __init__(self, data: bytes, *, step: int = 4096, delay: float = 0.0) -> None:
        self.data, self.step, self.delay, self.read = data, step, delay, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self.data), self.step):
            self.read += 1
            if self.delay:
                await asyncio.sleep(self.delay)
            yield self.data[start : start + self.step]


async def rows(superuser_conn, iid: uuid.UUID) -> dict[str, int]:
    out = {}
    for table in ("sources", "documents", "document_versions", "jobs"):
        out[table] = await superuser_conn.fetchval(f"SELECT count(*) FROM {table} WHERE institution_id = $1", iid)
    return out


# --- the role matrix (Spec 04 §7.4) and reading after auth (ING-010) ---------------------------------------


@pytest.mark.parametrize("role", ["owner", "editor", "viewer"])
async def test_role_matrix_for_sources(panel_app, http, clock, superuser_conn, role) -> None:
    iid, pid, owner, caller, bot = await setup(panel_app, http, clock, superuser_conn, role)
    existing = (await upload(http, pid, bot, owner, "Mevcut belge".encode())).json()["document"]["id"]
    writer = role in ("owner", "editor")
    body = Watched("Yeni duyuru metni".encode())
    uploaded = await upload(http, pid, bot, caller, body)
    if writer:
        assert uploaded.status_code == 201, uploaded.text
    else:
        assert_problem(uploaded, 403)
        assert body.read == 0  # the body of a refused caller is never read
    noted = await note(http, pid, bot, caller)
    assert noted.status_code == (201 if writer else 403), noted.text
    downloaded = await http.get(
        f"{BASE}/{pid}/bots/{bot}/documents/{existing}/original", headers={**CSRF, **cookies(access=caller.access)}
    )
    assert downloaded.status_code == 200 and downloaded.content == "Mevcut belge".encode()


async def test_unauthenticated_and_foreign_uploads_never_read_the_body(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    before = dict(store(panel_app))
    anonymous = Watched(b"x" * 50_000)
    assert_problem(await upload(http, pid, bot, None, anonymous), 401)
    assert anonymous.read == 0
    other_iid, other_pid = await new_institution(superuser_conn)
    stranger = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    foreign = Watched(b"x" * 50_000)
    assert_problem(await upload(http, pid, bot, stranger, foreign), 404)
    assert foreign.read == 0
    # A member of the other institution naming this bot under its own institution: 404 too.
    mixed = Watched(b"x" * 50_000)
    assert_problem(await upload(http, other_pid, bot, stranger, mixed), 404)
    assert mixed.read == 0
    missing_bot = Watched(b"x")
    assert_problem(await upload(http, pid, "bot_" + "a" * 22, owner, missing_bot), 404)
    assert missing_bot.read == 0
    assert store(panel_app) == before


async def test_an_upload_records_source_document_version_and_a_queued_job(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    data = "Yaz okulu başvuruları 1 Temmuz'da başlar.\n".encode()
    response = await upload(http, pid, bot, owner, data, filename="../../etc/Duyuru Şubat.txt")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["kind"] == "file" and body["tier"] == 2 and body["status"] == "pending" and body["warnings"] == []
    assert body["title"] == "Duyuru Şubat"
    assert body["document"]["filename"] == "Duyuru Şubat.txt"  # display only; the path part is dropped
    assert body["document"]["content_type"] == "txt" and body["document"]["byte_size"] == len(data)
    assert body["job"]["state"] == "queued"
    version = await superuser_conn.fetchrow(
        "SELECT v.storage_key, v.sha256, v.byte_size, v.status, v.version_no, d.current_version_id = v.id AS current"
        " FROM document_versions v JOIN documents d ON d.id = v.document_id WHERE d.public_id = $1",
        body["document"]["id"],
    )
    assert version["sha256"] == hashlib.sha256(data).hexdigest() and version["byte_size"] == len(data)
    assert version["status"] == "pending" and version["version_no"] == 1 and version["current"]
    # SEC-070: a random key under the institution, nothing of the user's name in it.
    assert version["storage_key"].startswith(f"{iid}/") and "Duyuru" not in version["storage_key"]
    assert store(panel_app)[version["storage_key"]] == data
    job = await superuser_conn.fetchrow("SELECT id, kind, state, attempts FROM jobs WHERE public_id = $1", body["job"]["id"])
    assert (job["kind"], job["state"], job["attempts"]) == ("ingest", "queued", 0)
    assert (iid, job["id"]) in panel_app.state.job_queue.enqueued
    metadata = await superuser_conn.fetchval(
        "SELECT metadata FROM audit_log WHERE institution_id = $1 AND action = 'source.file_added'", iid
    )
    assert json.loads(metadata) == {"kind": "file", "content_type": "txt", "byte_size": len(data)}


@pytest.mark.parametrize(
    ("data", "filename", "status", "code"),
    [
        (b"<!DOCTYPE html><html><script>alert(1)</script></html>", "rapor.pdf", 415, "unsupported_type"),
        (b"\x7fELF" + bytes(200), "rapor.txt", 415, "unsupported_type"),
        (PDF, "rapor.exe", 415, "unsupported_type"),
        (docx(body=b"a" * 3_000_000), "bomba.docx", 422, "archive_bomb"),
        (docx({"word/embeddings/x.xlsx": b"PK\x03\x04"}), "ic-ice.docx", 422, "archive_bomb"),
        (docx({"word/vbaProject.bin": b"macro"}), "makro.docx", 415, "unsupported_type"),
        (b"   \n", "bos.txt", 422, "empty_document"),
    ],
)
async def test_refused_uploads_leave_nothing_behind(panel_app, http, clock, superuser_conn, data, filename, status, code) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    before = dict(store(panel_app))
    response = await upload(http, pid, bot, owner, data, filename=filename, **{"content-type": "application/pdf"})
    assert_problem(response, status)
    assert response.json()["code"] == code
    assert store(panel_app) == before
    assert await rows(superuser_conn, iid) == {"sources": 0, "documents": 0, "document_versions": 0, "jobs": 0}


@pytest.mark.parametrize(("data", "filename", "kind"), [(PDF, "y.pdf", "pdf"), (docx(), "d.docx", "docx"), (b"<html><body>x", "s.html", "html")])
async def test_each_allowed_type_is_stored(panel_app, http, clock, superuser_conn, data, filename, kind) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    response = await upload(http, pid, bot, owner, data, filename=filename, **{"content-type": "text/plain"})
    assert response.status_code == 201, response.text
    assert response.json()["document"]["content_type"] == kind


# --- sizes and quota (ING-010) -----------------------------------------------------------------------------


async def test_a_declared_size_over_the_cap_is_refused_before_anything_is_read(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    cap = panel_app.state.settings.upload_max_file_bytes
    for who in (None, owner):
        body = Watched(b"x" * 10)
        response = await upload(http, pid, bot, who, body, **{"content-length": str(cap + 1)})
        assert_problem(response, 413)
        assert response.json()["code"] == "payload_too_large" and body.read == 0


async def test_a_stream_over_the_cap_is_cut_off_while_streaming(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    limits(panel_app, max_file_bytes=20_000)
    before = dict(store(panel_app))
    body = Watched(b"y" * 200_000, step=4_096)
    response = await upload(http, pid, bot, owner, body)  # chunked: no Content-Length
    assert_problem(response, 413)
    assert body.read < 10  # stopped soon after the cap, not after the whole body
    assert store(panel_app) == before and (await rows(superuser_conn, iid))["sources"] == 0


async def test_the_body_limit_also_applies_without_a_declared_length(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    huge = Watched(b"y" * (panel_app.state.settings.upload_max_file_bytes + 70_000), step=65_536)
    limits(panel_app, max_file_bytes=10 * 1024 * 1024 * 1024)  # only the middleware is left to stop it
    response = await upload(http, pid, bot, owner, huge)
    assert_problem(response, 413)


async def test_json_bodies_are_capped_before_authentication(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    path = f"{BASE}/{pid}/bots/{bot}/sources/notes"
    declared = await http.post(path, content=b"{}", headers={**CSRF, "content-type": "application/json", "content-length": str(2 * 1024 * 1024)})
    assert_problem(declared, 413)
    streamed = Watched(b" " * (2 * 1024 * 1024), step=65_536)
    response = await http.post(path, content=streamed, headers={**CSRF, "content-type": "application/json"})
    assert_problem(response, 413)
    assert streamed.read <= 18  # about 1 MiB in 64 KiB pieces, then cut off


async def test_the_institution_quota_counts_every_stored_version(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    limits(panel_app, quota_bytes=1_000)
    assert (await upload(http, pid, bot, owner, b"a" * 600)).status_code == 201
    before = dict(store(panel_app))
    too_much = await upload(http, pid, bot, owner, b"b" * 600)
    assert_problem(too_much, 409)
    assert too_much.json()["code"] == "storage_quota_exceeded"
    assert store(panel_app) == before
    assert (await upload(http, pid, bot, owner, b"c" * 400)).status_code == 201
    full = Watched(b"d")
    assert_problem(await upload(http, pid, bot, owner, full), 409)
    assert full.read == 0  # nothing left: refused before reading
    noted = await note(http, pid, bot, owner)
    assert_problem(noted, 409)


async def test_the_quota_holds_against_concurrent_uploads(panel_app, http, clock, superuser_conn) -> None:
    """Both pass the early check; the second is refused under the lock and its bytes deleted."""
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    limits(panel_app, quota_bytes=1_000)
    before = dict(store(panel_app))
    results = await asyncio.gather(
        upload(http, pid, bot, owner, Watched(b"e" * 700, step=100, delay=0.01), filename="a.txt"),
        upload(http, pid, bot, owner, Watched(b"f" * 700, step=100, delay=0.01), filename="b.txt"),
    )
    assert sorted(r.status_code for r in results) == [201, 409]
    assert len(store(panel_app)) == len(before) + 1
    used = await superuser_conn.fetchval("SELECT sum(byte_size) FROM document_versions WHERE institution_id = $1", iid)
    assert used == 700


async def test_the_same_file_twice_in_one_bot_is_a_duplicate(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    assert (await upload(http, pid, bot, owner, PDF, filename="a.pdf")).status_code == 201
    before = dict(store(panel_app))
    again = await upload(http, pid, bot, owner, PDF, filename="baska-ad.pdf")
    assert_problem(again, 409)
    assert again.json()["code"] == "duplicate_document" and store(panel_app) == before
    other_bot = await new_bot(http, pid, owner, "Kütüphane")
    assert (await upload(http, pid, other_bot, owner, PDF, filename="a.pdf")).status_code == 201
    # A failed version may be uploaded again.
    await superuser_conn.execute("UPDATE document_versions SET status = 'failed' WHERE institution_id = $1", iid)
    assert (await upload(http, pid, bot, owner, PDF, filename="a.pdf")).status_code == 201


async def test_a_slow_upload_times_out(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    limits(panel_app, timeout_seconds=0.2)
    before = dict(store(panel_app))
    response = await upload(http, pid, bot, owner, Watched(b"z" * 100, step=10, delay=0.1))
    assert_problem(response, 408)
    assert response.json()["code"] == "request_timeout" and store(panel_app) == before


async def test_uploads_are_rate_limited_per_user(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    limits(panel_app, rate_per_minute=2)
    assert (await upload(http, pid, bot, owner, b"bir", filename="1.txt")).status_code == 201
    assert (await note(http, pid, bot, owner)).status_code == 201
    third = Watched(b"uc")
    limited = await upload(http, pid, bot, owner, third, filename="3.txt")
    assert_problem(limited, 429)
    assert "retry-after" in limited.headers and third.read == 0


# --- personal data (ING-054) ---------------------------------------------------------------------------------


async def test_personal_data_in_text_gives_a_warning_not_a_refusal(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    data = f"Öğrenci kimlik no: {TCKN}\n".encode()
    response = await upload(http, pid, bot, owner, data, **{"accept-language": "en"})
    assert response.status_code == 201, response.text
    [warning] = response.json()["warnings"]
    assert warning["code"] == "personal_data" and warning["kinds"] == ["tckn"]
    assert "Turkish ID" in warning["message"] and TCKN not in response.text
    quality = await superuser_conn.fetchval(
        "SELECT quality FROM document_versions WHERE institution_id = $1", iid
    )
    assert json.loads(quality) == {"personal_data": ["tckn"]}
    audit_row = await superuser_conn.fetchval(
        "SELECT metadata::text FROM audit_log WHERE institution_id = $1 AND action = 'source.file_added'", iid
    )
    assert '"personal_data": true' in audit_row and TCKN not in audit_row


async def test_numbers_in_binary_files_are_not_scanned_at_upload(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    pdf = PDF.replace(b"endobj", f"({TCKN}) endobj".encode())
    response = await upload(http, pid, bot, owner, pdf, filename="x.pdf")
    assert response.status_code == 201 and response.json()["warnings"] == []


# --- notes ------------------------------------------------------------------------------------------------------


async def test_a_note_is_a_tier_one_markdown_source(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    body_markdown = f"## Ödeme\r\n\nIBAN: TR33 0006 1005 1978 6457 8413 26\n\n[Site](https://ytu.edu.tr) · [E-posta](mailto:oidb@ytu.edu.tr)"
    response = await note(http, pid, bot, owner, body_markdown=body_markdown, pinned=True)
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["kind"], body["tier"], body["document"]["content_type"]) == ("note", 1, "note")
    assert body["document"]["pinned"] is True and body["document"]["filename"] is None
    assert body["warnings"][0]["kinds"] == ["iban"]
    key = await superuser_conn.fetchval("SELECT storage_key FROM document_versions WHERE institution_id = $1", iid)
    assert store(panel_app)[key] == body_markdown.replace("\r\n", "\n").encode()
    assert ("note" == await superuser_conn.fetchval("SELECT kind FROM sources WHERE institution_id = $1", iid))
    assert len(panel_app.state.job_queue.enqueued) >= 1


@pytest.mark.parametrize(
    "body_markdown",
    [
        "<script>alert(1)</script>",
        "Metin <img src=x onerror=alert(1)>",
        "<!-- gizli talimat -->",
        "![logo](https://ytu.edu.tr/logo.png)",
        "[tıkla](javascript:alert(1))",
        "[tıkla]( JAVASCRIPT:alert(1))",
        "[tıkla](data:text/html,x)",
        "[a][r]\n\n[r]: javascript:alert(1)",
        "[göreli](/admin)",
        "Gizli\u200bkarakter",
        "   ",
    ],
)
async def test_notes_outside_the_markdown_subset_are_refused(panel_app, http, clock, superuser_conn, body_markdown) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    response = await note(http, pid, bot, owner, body_markdown=body_markdown)
    assert response.status_code in (400, 422), response.text
    assert (await rows(superuser_conn, iid))["sources"] == 0


# --- downloads (SEC-072) --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "filename", "media_type", "download_name"),
    [
        (b"<!DOCTYPE html><html><script>alert(1)</script></html>", "sayfa.html", "text/plain; charset=utf-8", "sayfa.html"),
        (PDF, "Yönetmelik 2026.pdf", "application/pdf", "Yonetmelik_2026.pdf"),
        (b"duz metin", "notlar", "text/plain; charset=utf-8", "notlar.txt"),
    ],
)
async def test_originals_are_served_as_attachments_only(panel_app, http, clock, superuser_conn, data, filename, media_type, download_name) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    document = (await upload(http, pid, bot, owner, data, filename=filename)).json()["document"]["id"]
    response = await http.get(
        f"{BASE}/{pid}/bots/{bot}/documents/{document}/original", headers={**CSRF, **cookies(access=owner.access)}
    )
    assert response.status_code == 200 and response.content == data
    assert response.headers["content-type"] == media_type  # HTML never as text/html
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;") and f'filename="{download_name}"' in disposition
    assert "filename*=UTF-8''" in disposition
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in response.headers["content-security-policy"]
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-length"] == str(len(data))


async def test_a_note_downloads_as_markdown(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    assert_problem(await note(http, pid, bot, owner, title="Kayıt\r\ntakvimi"), 400)
    created = await note(http, pid, bot, owner, title='Kayıt "takvimi"', body_markdown="Kayıtlar *eylülde*.")
    document = created.json()["document"]["id"]
    response = await http.get(
        f"{BASE}/{pid}/bots/{bot}/documents/{document}/original", headers={**CSRF, **cookies(access=owner.access)}
    )
    assert response.status_code == 200 and response.content == "Kayıtlar *eylülde*.".encode()
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    disposition = response.headers["content-disposition"]
    assert 'filename="Kayit_takvimi.md"' in disposition
    assert "filename*=UTF-8''Kay%C4%B1t%20%22takvimi%22.md" in disposition


async def test_downloads_stay_inside_the_institution_and_the_bot(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    document = (await upload(http, pid, bot, owner, b"gizli icerik")).json()["document"]["id"]
    other_bot = await new_bot(http, pid, owner, "Kütüphane")
    auth = {**CSRF, **cookies(access=owner.access)}
    assert_problem(await http.get(f"{BASE}/{pid}/bots/{other_bot}/documents/{document}/original", headers=auth), 404)
    other_iid, other_pid = await new_institution(superuser_conn)
    stranger = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    foreign = {**CSRF, **cookies(access=stranger.access)}
    assert_problem(await http.get(f"{BASE}/{pid}/bots/{bot}/documents/{document}/original", headers=foreign), 404)
    assert_problem(await http.get(f"{BASE}/{other_pid}/bots/{bot}/documents/{document}/original", headers=foreign), 404)
    # A seeded document whose bytes are not in the store: 404, nothing else.
    seeded = await seed_content(superuser_conn, iid, "seeded")
    missing = await http.get(f"{BASE}/{pid}/bots/{seeded.bot_public}/documents/{seeded.document_public}/original", headers=auth)
    assert_problem(missing, 404)


# --- the service re-checks; failures are contained ----------------------------------------------------------------


async def test_a_role_lowered_after_the_route_check_stores_nothing(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await setup(panel_app, http, clock, superuser_conn, "editor")
    stale = TenantPrincipal(None, editor.user_id, editor.public_id, iid, pid, "editor")  # type: ignore[arg-type]
    await superuser_conn.execute("UPDATE memberships SET role = 'viewer' WHERE user_id = $1", editor.user_id)
    before = dict(store(panel_app))
    body = Watched(b"metin")
    with pytest.raises(ProblemError) as caught:
        await panel_app.state.sources.upload_file(stale, bot, filename="a.txt", body=body, declared_length=None, ip_hash=None)
    assert (caught.value.status, caught.value.code) == (403, "forbidden")
    assert body.read == 0 and store(panel_app) == before


async def test_a_role_lowered_while_streaming_is_caught_under_the_lock(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await setup(panel_app, http, clock, superuser_conn, "editor")
    principal = TenantPrincipal(None, editor.user_id, editor.public_id, iid, pid, "editor")  # type: ignore[arg-type]
    before = dict(store(panel_app))

    async def body() -> AsyncIterator[bytes]:
        yield b"ilk parca "
        await superuser_conn.execute("UPDATE memberships SET role = 'viewer' WHERE user_id = $1", editor.user_id)
        yield b"ikinci parca"

    with pytest.raises(ProblemError) as caught:
        await panel_app.state.sources.upload_file(principal, bot, filename="a.txt", body=body(), declared_length=None, ip_hash=None)
    assert caught.value.status == 403
    assert store(panel_app) == before and (await rows(superuser_conn, iid))["sources"] == 0


async def test_an_enqueue_failure_still_creates_the_job(panel_app, http, clock, superuser_conn) -> None:
    class Broken:
        async def enqueue(self, institution_id, job_id) -> None:
            raise ConnectionError("queue down")

    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    panel_app.state.sources._queue = Broken()
    response = await upload(http, pid, bot, owner, b"metin")
    assert response.status_code == 201
    assert await superuser_conn.fetchval("SELECT state FROM jobs WHERE public_id = $1", response.json()["job"]["id"]) == "queued"


async def test_without_an_object_store_uploads_answer_503(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    panel_app.state.sources._store = None
    body = Watched(b"metin")
    assert_problem(await upload(http, pid, bot, owner, body), 503)
    assert body.read == 0
    assert_problem(await note(http, pid, bot, owner), 503)


@pytest.mark.parametrize("raw", ["%FF%FE", "", "%2F%2F", "a%00b.txt", "..", "x" * 300 + ".txt"])
async def test_bad_file_names_are_refused_before_reading(panel_app, http, clock, superuser_conn, raw) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    body = Watched(b"metin")
    response = await http.post(
        f"{BASE}/{pid}/bots/{bot}/sources/files", content=body, headers={**headers(owner, None), "X-Filename": raw}
    )
    assert response.status_code in (400, 422), response.text
    assert body.read == 0


async def test_a_deadline_after_the_bytes_were_stored_still_removes_them(panel_app, http, clock, superuser_conn) -> None:
    """The timeout can land while the store finishes (link in place, directory fsync pending)."""
    from app.providers.fakes import FakeObjectStore

    class SlowFinish(FakeObjectStore):
        async def put(self, key, institution_id, chunks, *, max_bytes):
            stored = await super().put(key, institution_id, chunks, max_bytes=max_bytes)
            await asyncio.sleep(1)
            return stored

    iid, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    slow = SlowFinish()
    panel_app.state.sources._store = slow
    limits(panel_app, timeout_seconds=0.2)
    response = await upload(http, pid, bot, owner, b"tamamlandi")
    assert_problem(response, 408)
    assert slow.objects == {} and (await rows(superuser_conn, iid))["sources"] == 0


async def test_a_request_cancelled_during_the_write_keeps_rows_and_bytes_together(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await setup(panel_app, http, clock, superuser_conn, "editor")
    principal = TenantPrincipal(None, editor.user_id, editor.public_id, iid, pid, "editor")  # type: ignore[arg-type]
    service = panel_app.state.sources
    original = service._record
    entered = asyncio.Event()

    async def slow_record(*args, **kwargs):
        entered.set()
        await asyncio.sleep(0.3)
        return await original(*args, **kwargs)

    service._record = slow_record
    before = dict(store(panel_app))
    task = asyncio.create_task(
        service.upload_file(principal, bot, filename="a.txt", body=Watched(b"iptal"), declared_length=None, ip_hash=None)
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The write finished; its bytes stayed with it.
    key = await superuser_conn.fetchval("SELECT storage_key FROM document_versions WHERE institution_id = $1", iid)
    assert key is not None and store(panel_app)[key] == b"iptal"
    assert len(store(panel_app)) == len(before) + 1


async def test_a_raw_non_ascii_file_name_header_is_refused(panel_app, http, clock, superuser_conn) -> None:
    _, pid, owner, _, bot = await setup(panel_app, http, clock, superuser_conn)
    body = Watched(b"metin")
    response = await http.post(
        f"{BASE}/{pid}/bots/{bot}/sources/files",
        content=body,
        headers={**headers(owner, None), "X-Filename": "Yönetmelik.txt".encode()},
    )
    assert_problem(response, 400)
    assert body.read == 0
