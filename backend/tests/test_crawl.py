# covers: ING-070, ING-071, ING-081, ING-083, ING-084, ING-085, ING-090, ING-091, ING-093, ING-094, SEC-002, SEC-081
"""Crawling a website target (#153): the panel's targets, the crawl job against a fake site, what
changes between crawls, and announcements leaving search."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import timedelta

import httpx
import pytest

from app.ids import public_id, uuid7
from app.services.content.job_states import JobFailure
from app.services.content.jobs import JobRunner
from app.services.crawl.page import PageInfo
from app.services.crawl.runner import CrawlRunner
from app.services.crawl.targets import expire_announcements, schedule_due
from tests.test_ingest import pipeline, run
from tests.test_jobs import POLICY
from tests.test_members import req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)
from tests.test_push import api, make_key
from tests.test_sources import setup
from tests.test_ssrf_guard import Site

pytestmark = [pytest.mark.db, pytest.mark.redis]

DOMAIN = "okul.edu.tr"
HOME = "https://www.okul.edu.tr/"
PUBLIC = "93.184.216.34"
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def html(title: str, body: str, *links: str, date: str | None = None) -> str:
    anchors = "".join(f'<a href="{link}">x</a>' for link in links)
    when = f'<time datetime="{date}">' if date else ""
    return f"<html><head><title>{title}</title></head><body>{when}<p>{body}</p>{anchors}</body></html>"


class Reader:
    """Describes a page as the sandbox would: its title, links, `<time>` date and text fingerprint."""

    async def page(self, data: bytes) -> PageInfo:
        text = data.decode("utf-8")
        if "BOZUK" in text:
            raise JobFailure("corrupt_document")
        body = re.sub(r"<[^>]+>", " ", re.sub(r"<title>.*?</title>", "", text)).strip()
        dates = {"time": m[1]} if (m := re.search(r'<time datetime="([0-9-]{10})">', text)) else {}
        return PageInfo(
            title=(re.search(r"<title>(.*?)</title>", text) or [None, ""])[1],
            base=None,
            links=tuple(re.findall(r'href="([^"]+)"', text)),
            dates=dates,
            noindex='name="robots" content="noindex"' in text,
            scripts=text.count("<script"),
            chars=len(body),
            sha256=hashlib.sha256(body.encode()).hexdigest() if body else None,
        )


class WebSite:
    """Pages by path; a page is a string (HTML), bytes (a file), an int (a status) or a tuple
    (status, headers, body)."""

    def __init__(self, pages: dict[str, object]) -> None:
        self.pages = pages
        self.asked: list[str] = []
        self.conditional: list[str] = []
        self.site = Site({"www.okul.edu.tr": [[PUBLIC]], "okul.edu.tr": [[PUBLIC]]}, self.answer)

    def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        self.asked.append(path)
        if "if-none-match" in request.headers:
            self.conditional.append(path)
        page = self.pages.get(path, 404)
        if isinstance(page, tuple):
            status, headers, body = page
            return httpx.Response(status, headers=headers, content=body)
        if isinstance(page, int):
            return httpx.Response(page)
        if isinstance(page, bytes):
            return httpx.Response(200, headers={"content-type": "application/pdf"}, content=page)
        etag = '"' + hashlib.sha256(page.encode()).hexdigest()[:16] + '"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304)
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8", "etag": etag}, text=page)


async def no_wait(host: str, delay: float) -> None:
    return None


def crawler(panel_app, site: WebSite) -> CrawlRunner:
    return CrawlRunner(
        panel_app.state.db,
        panel_app.state.object_store,
        Queue(),
        site.site.fetcher,
        Reader(),
        no_wait,
        panel_app.state.clock,
        quota_bytes=1024**3,
    )


class Queue:
    def __init__(self) -> None:
        self.jobs: list[uuid.UUID] = []

    async def enqueue(self, institution_id: uuid.UUID, job_id: uuid.UUID) -> None:
        self.jobs.append(job_id)


async def verified(conn, iid, host: str = DOMAIN) -> None:
    await conn.execute(
        "INSERT INTO domains (id, public_id, institution_id, hostname, verification_method, token, verified_at)"
        " VALUES ($1, $2, $3, $4, 'dns_txt', $5, now())",
        uuid7(), public_id("dom"), iid, host, uuid.uuid4().hex,
    )


async def ready(panel_app, http, clock, conn, role: str = "editor"):
    iid, pid, owner, editor, bot = await setup(panel_app, http, clock, conn, role)
    await verified(conn, iid)
    return iid, pid, owner, editor, bot


async def target(http, pid, bot, who, **body):
    payload = {"name": "Duyurular", "start_urls": [HOME + "duyurular"], **body}
    return await req(http, "POST", f"/{pid}/bots/{bot}/crawl-targets", who, payload)


async def crawl(panel_app, conn, iid, site: WebSite, job_public: str) -> str | None:
    job = await conn.fetchval("SELECT id FROM jobs WHERE public_id = $1", job_public)
    runner = JobRunner(panel_app.state.db, crawler(panel_app, site).handlers(), POLICY)
    return await runner.run(iid, job)


async def again(panel_app, http, clock, conn, iid, pid, bot, who, made, site) -> dict:
    """The next scheduled crawl, run; the target as the panel then shows it. Its time is moved
    instead of the clock, so the members' sessions stay valid."""
    await conn.execute("UPDATE crawl_targets SET next_run_at = $2 WHERE public_id = $1", made["id"], clock() - timedelta(seconds=1))
    queue = Queue()
    assert await schedule_due(panel_app.state.db, queue, clock) >= 1
    job = await conn.fetchval("SELECT public_id FROM jobs WHERE id = $1", queue.jobs[-1])
    assert await crawl(panel_app, conn, iid, site, job) == "done"
    return await listed(http, pid, bot, who, made["id"])


async def listed(http, pid, bot, who, target_id) -> dict:
    items = (await req(http, "GET", f"/{pid}/bots/{bot}/crawl-targets", who)).json()["items"]
    return next(item for item in items if item["id"] == target_id)


async def pages(conn, made) -> dict[str, dict]:
    rows = await conn.fetch(
        "SELECT p.url, p.content_hash, p.consecutive_failures, d.public_id AS document, d.expires_at, d.title,"
        " d.is_announcement, d.published_at, (SELECT count(*) FROM document_versions v WHERE v.document_id = d.id) AS versions"
        " FROM crawl_pages p JOIN crawl_targets t ON t.id = p.target_id LEFT JOIN documents d ON d.id = p.document_id"
        " WHERE t.public_id = $1",
        made["id"],
    )
    return {r["url"].removeprefix(HOME): dict(r) for r in rows}


SITE = {
    "/robots.txt": "User-agent: *\nDisallow: /gizli\n",
    "/duyurular": html("Duyurular", "Güncel duyurular listesi.", "/duyurular/burs", "/duyurular/ders?utm_source=x", "/gizli/x", "https://baska.com/", "/belgeler/takvim.pdf"),
    "/duyurular/burs": html("Burs duyurusu", "Burs başvuruları 5 Mart'ta biter.", date="2026-11-01"),
    "/duyurular/ders": html("Ders kaydı", "Ders kaydı 1 Şubat'ta başlar.", "/duyurular/burs"),
    "/gizli/x": html("Gizli", "Okunmamalı."),
    "/belgeler/takvim.pdf": PDF,
}


async def test_a_first_crawl_reads_the_site_and_waits_for_approval(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await ready(panel_app, http, clock, superuser_conn)
    created = await target(http, pid, bot, editor, is_announcement=True)
    assert created.status_code == 201, created.text
    made = created.json()
    assert (made["awaiting_approval"], made["enabled"], made["job_state"]) == (True, True, "queued")
    site = WebSite(dict(SITE))
    assert await crawl(panel_app, superuser_conn, iid, site, made["job_id"]) == "done"

    seen = await pages(superuser_conn, made)
    assert set(seen) == {"duyurular", "duyurular/burs", "duyurular/ders", "belgeler/takvim.pdf"}
    assert "/gizli/x" not in site.asked  # robots.txt
    assert seen["duyurular/burs"]["is_announcement"] and seen["duyurular/burs"]["published_at"].date().isoformat() == "2026-11-01"
    assert seen["duyurular/burs"]["expires_at"] == seen["duyurular/burs"]["published_at"] + timedelta(days=180)
    assert seen["duyurular"]["published_at"] is None and seen["duyurular"]["expires_at"] is None  # no date: permanent
    assert seen["duyurular/burs"]["title"] == "Burs duyurusu"
    view = await listed(http, pid, bot, editor, made["id"])
    summary = view["last_summary"]
    assert (summary["added"], summary["kept"], view["pages"], view["job_state"]) == (4, 4, 4, "done")
    assert view["awaiting_approval"] is True

    # Every page is a document of the target's one source, ingested by its own job, found after approval.
    jobs = await superuser_conn.fetch(
        "SELECT j.id FROM jobs j WHERE j.institution_id = $1 AND j.kind = 'ingest' ORDER BY j.created_at", iid
    )
    assert len(jobs) == 4
    for job in jobs[:3]:  # the PDF is scripted only for HTML here
        await run(panel_app, iid, job["id"], pipeline(panel_app))
    found = "SELECT count(*) FROM chunks WHERE institution_id = $1 AND is_active"
    assert await superuser_conn.fetchval(found, iid) == 0
    assert (await req(http, "POST", f"/{pid}/bots/{bot}/sources/{made['source_id']}/approve", editor)).status_code == 204
    assert await superuser_conn.fetchval(found, iid) > 0


async def test_later_crawls_change_only_what_changed(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await ready(panel_app, http, clock, superuser_conn)
    made = (await target(http, pid, bot, editor)).json()
    site = WebSite(dict(SITE))
    await crawl(panel_app, superuser_conn, iid, site, made["job_id"])
    before = await pages(superuser_conn, made)

    site.asked.clear()
    view = await again(panel_app, http, clock, superuser_conn, iid, pid, bot, editor, made, site)
    assert view["last_summary"]["added"] == view["last_summary"]["changed"] == 0
    assert "/duyurular/burs" in site.conditional  # asked with its ETag: answered 304
    assert await pages(superuser_conn, made) == before

    site.pages["/duyurular/ders"] = html("Ders kaydı", "Ders kaydı 8 Şubat'ta başlar.", "/duyurular/burs")
    site.pages["/duyurular/burs"] = 404
    view = await again(panel_app, http, clock, superuser_conn, iid, pid, bot, editor, made, site)
    assert view["last_summary"]["changed"] == 1 and view["last_summary"]["removed"] == 0  # one 404 is not gone yet
    assert [c for c in view["last_summary"]["changes"]] == [{"change": "changed", "url": HOME + "duyurular/ders"}]
    now = await pages(superuser_conn, made)
    assert now["duyurular/ders"]["versions"] == 2 and now["duyurular/ders"]["document"] == before["duyurular/ders"]["document"]
    assert now["duyurular/burs"]["consecutive_failures"] == 1 and now["duyurular/burs"]["expires_at"] is None

    view = await again(panel_app, http, clock, superuser_conn, iid, pid, bot, editor, made, site)
    assert view["last_summary"]["removed"] == 1
    gone = (await pages(superuser_conn, made))["duyurular/burs"]
    assert gone["content_hash"] is None and gone["expires_at"] is not None and gone["document"] is not None

    site.pages["/duyurular/burs"] = html("Burs duyurusu", "Burs başvuruları 5 Mart'ta biter.")
    view = await again(panel_app, http, clock, superuser_conn, iid, pid, bot, editor, made, site)
    back = (await pages(superuser_conn, made))["duyurular/burs"]
    assert view["last_summary"]["added"] == 1 and back["versions"] == 2  # back in search: added again and back["expires_at"] is None


async def test_a_site_that_cannot_say_what_it_allows_is_not_read(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await ready(panel_app, http, clock, superuser_conn)
    made = (await target(http, pid, bot, editor)).json()
    site = WebSite({**SITE, "/robots.txt": 503})
    assert await crawl(panel_app, superuser_conn, iid, site, made["job_id"]) == "failed"
    assert site.asked == ["/robots.txt"]
    view = await listed(http, pid, bot, editor, made["id"])
    assert view["job_error"]["code"] == "site_unreachable"

    # "Too many requests" for robots.txt is no permission either.
    made = (await target(http, pid, bot, editor, name="Yavaş", start_urls=[HOME + "duyurular/burs"])).json()
    site = WebSite({**SITE, "/robots.txt": 429})
    assert await crawl(panel_app, superuser_conn, iid, site, made["job_id"]) == "failed"
    # No robots.txt at all (404): everything may be read.
    made = (await target(http, pid, bot, editor, name="Fakülte", start_urls=[HOME + "duyurular/ders"])).json()
    site = WebSite({**SITE, "/robots.txt": 404})
    assert await crawl(panel_app, superuser_conn, iid, site, made["job_id"]) == "done"


async def test_what_a_target_may_read(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await ready(panel_app, http, clock, superuser_conn)
    for bad in (
        {"start_urls": ["https://baska.edu.tr/"]},  # no verified domain
        {"start_urls": ["http://127.0.0.1/"]},
    ):
        assert_problem(await target(http, pid, bot, editor, **bad), 409)
    for bad in (
        {"start_urls": [HOME + "belge.pdf"]},
        {"include_patterns": ["duyuru"]},
        {"exclude_patterns": ["/a\\b"]},
        {"start_urls": [HOME + "gizli"], "exclude_patterns": ["/gizli"]},
        {"max_pages": 501},
        {"start_urls": []},
    ):
        assert_problem(await target(http, pid, bot, editor, **bad), 400 if "max_pages" not in bad and bad.get("start_urls") != [] else 422)
    viewer_iid, viewer_pid, viewer_owner, viewer, viewer_bot = await setup(panel_app, http, clock, superuser_conn, "viewer")
    assert_problem(await target(http, viewer_pid, viewer_bot, viewer), 403)

    made = (await target(http, pid, bot, editor, exclude_patterns=["/arsiv*"])).json()
    path = f"/{pid}/bots/{bot}/crawl-targets/{made['id']}"
    changed = await req(http, "PATCH", path, editor, {"name": "Tüm duyurular", "exclude_patterns": ["/arsiv*", "/eski*"], "enabled": False})
    assert changed.status_code == 200, changed.text
    assert (changed.json()["name"], changed.json()["enabled"]) == ("Tüm duyurular", False)
    assert_problem(await req(http, "PATCH", path, editor, {"exclude_patterns": []}), 409)  # reading more is a new target
    assert_problem(await req(http, "PATCH", path, editor, {"start_urls": [HOME]}), 422)


async def test_crawl_now_is_limited_and_never_doubles_a_running_crawl(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await ready(panel_app, http, clock, superuser_conn)
    made = (await target(http, pid, bot, editor)).json()
    path = f"/{pid}/bots/{bot}/crawl-targets/{made['id']}/run"
    first = await req(http, "POST", path, editor)
    assert first.status_code == 202 and first.json()["job_id"] == made["job_id"]  # still queued: the same job
    await crawl(panel_app, superuser_conn, iid, WebSite(dict(SITE)), made["job_id"])
    second = (await req(http, "POST", path, editor)).json()
    assert second["job_id"] != made["job_id"]
    await req(http, "POST", path, editor)
    assert_problem(await req(http, "POST", path, editor), 429)

    key = await make_key(http, pid, owner)
    other = await setup(panel_app, http, clock, superuser_conn)
    assert_problem(await api(http, "POST", f"/bots/{other[4]}/crawl", key), 404)
    clock.advance(timedelta(hours=1, seconds=1))
    started = await api(http, "POST", f"/bots/{bot}/crawl", key)
    assert started.status_code == 202, started.text
    assert started.json()["job_ids"] == [second["job_id"]]  # that one never ran: named, not doubled


async def test_a_domain_in_use_is_not_removed_and_its_loss_stops_crawls(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await ready(panel_app, http, clock, superuser_conn)
    made = (await target(http, pid, bot, editor)).json()
    domain = await superuser_conn.fetchval("SELECT public_id FROM domains WHERE institution_id = $1", iid)
    assert_problem(await req(http, "DELETE", f"/{pid}/domains/{domain}", owner), 409)
    await superuser_conn.execute("UPDATE domains SET verified_at = NULL WHERE institution_id = $1", iid)
    assert await crawl(panel_app, superuser_conn, iid, WebSite(dict(SITE)), made["job_id"]) == "failed"
    assert_problem(await req(http, "POST", f"/{pid}/bots/{bot}/crawl-targets/{made['id']}/run", editor), 409)
    await superuser_conn.execute("UPDATE crawl_targets SET next_run_at = $2 WHERE public_id = $1", made["id"], clock())
    assert await schedule_due(panel_app.state.db, Queue(), clock) == 0

    assert (await req(http, "DELETE", f"/{pid}/bots/{bot}/crawl-targets/{made['id']}", editor)).status_code == 204
    assert await superuser_conn.fetchval("SELECT count(*) FROM sources WHERE institution_id = $1 AND kind = 'crawl_section'", iid) == 0
    assert (await req(http, "DELETE", f"/{pid}/domains/{domain}", owner)).status_code == 204


async def test_announcements_leave_search_on_day_181_unless_pinned(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot = await ready(panel_app, http, clock, superuser_conn)
    day = clock().date().isoformat()
    site = WebSite(
        {
            "/robots.txt": 404,
            "/duyurular": html("Duyurular", "Liste.", "/duyurular/a", "/duyurular/b", "/duyurular/eski"),
            # Past its date already: not stored, so it takes no place from a current one.
            "/duyurular/eski": html("Eski", "Eski duyuru metni.", date="2025-01-10"),
            "/duyurular/a": html("A", "Birinci duyuru metni.", date=day),
            "/duyurular/b": html("B", "İkinci duyuru metni.", date=day),
        }
    )
    made = (await target(http, pid, bot, editor, is_announcement=True)).json()
    await crawl(panel_app, superuser_conn, iid, site, made["job_id"])
    for job in await superuser_conn.fetch("SELECT id FROM jobs WHERE institution_id = $1 AND kind = 'ingest'", iid):
        await run(panel_app, iid, job["id"], pipeline(panel_app))
    await req(http, "POST", f"/{pid}/bots/{bot}/sources/{made['source_id']}/approve", editor)
    await superuser_conn.execute(
        "UPDATE chunks SET pinned = true FROM document_versions v JOIN documents d ON d.id = v.document_id"
        " WHERE chunks.document_version_id = v.id AND d.title = 'B'"
    )
    active = (
        "SELECT d.title, bool_or(c.is_active) FROM chunks c JOIN document_versions v ON v.id = c.document_version_id"
        " JOIN documents d ON d.id = v.document_id WHERE c.institution_id = $1 GROUP BY d.title ORDER BY d.title"
    )
    version = await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot)
    ends = await superuser_conn.fetchval("SELECT max(expires_at) FROM documents WHERE institution_id = $1", iid)
    assert ends.date() == clock().date() + timedelta(days=180)  # the day it was published, plus 180
    everything = [("A", True), ("B", True), ("Duyurular", True)]
    assert [tuple(r) for r in await superuser_conn.fetch(active, iid)] == everything
    clock.now = ends - timedelta(seconds=1)
    await expire_announcements(panel_app.state.db, clock)  # other tests' institutions may have some
    assert [tuple(r) for r in await superuser_conn.fetch(active, iid)] == everything
    assert await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot) == version
    clock.now = ends
    assert await expire_announcements(panel_app.state.db, clock) >= 1
    assert [tuple(r) for r in await superuser_conn.fetch(active, iid)] == [("A", False), ("B", True), ("Duyurular", True)]
    assert await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot) > version
