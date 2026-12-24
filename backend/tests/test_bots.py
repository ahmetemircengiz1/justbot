# covers: SEC-002, SEC-045, SEC-050, API-006, API-060, API-061, ING-071, ARC-042
"""Bot management in the panel: role matrix (Spec 04 §7.4), validation, step-up deletion, support reads."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import httpx
import pytest

from app.errors import ProblemError
from app.services.content.bots import MAX_BOTS_PER_INSTITUTION
from app.services.identity.members import TenantPrincipal
from tests.content_seed import public, seed_content
from tests.gate_seed import seed_gate_run
from tests.test_members import Member, audit, join, new_institution, req
from tests.test_panel_mfa import code_now, post as mfa_post
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)
from tests.test_platform_invites import gate_open, make_staff  # noqa: F401  (fixture)
from tests.test_support_grants import grant, staff_get

pytestmark = [pytest.mark.db, pytest.mark.redis]


async def create(http, pid: str, who: Member, **body) -> httpx.Response:
    return await req(http, "POST", f"/{pid}/bots", who, {"name": "Öğrenci İşleri Asistanı", **body})


async def bot_count(superuser_conn, iid: uuid.UUID) -> int:
    return await superuser_conn.fetchval("SELECT count(*) FROM bots WHERE institution_id = $1", iid)


async def audit_metadata(superuser_conn, iid: uuid.UUID, action: str) -> list[dict]:
    rows = await superuser_conn.fetch(
        "SELECT metadata FROM audit_log WHERE institution_id = $1 AND action = $2 ORDER BY chain_index", iid, action
    )
    return [json.loads(r["metadata"]) for r in rows]


# --- the role matrix (Spec 04 §7.4) --------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "editor", "viewer"])
async def test_role_matrix_for_bots(panel_app, http, clock, superuser_conn, role) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    caller = owner if role == "owner" else await join(panel_app, http, clock, superuser_conn, iid, role)
    existing = (await create(http, pid, owner, slug="existing")).json()["id"]
    writer = role in ("owner", "editor")

    def expect(response: httpx.Response, ok: int, allowed: bool) -> None:
        if allowed:
            assert response.status_code == ok, response.text
        else:
            assert_problem(response, 403)

    expect(await req(http, "GET", f"/{pid}/bots", caller), 200, True)
    expect(await req(http, "GET", f"/{pid}/bots/{existing}", caller), 200, True)
    expect(await create(http, pid, caller, slug="new-one"), 201, writer)
    expect(await req(http, "PATCH", f"/{pid}/bots/{existing}", caller, {"description": "Yeni açıklama"}), 200, writer)
    expect(await req(http, "POST", f"/{pid}/bots/{existing}/delete", caller, {"confirm_name": "Öğrenci İşleri Asistanı"}), 204, role == "owner")
    assert await bot_count(superuser_conn, iid) == {"owner": 1, "editor": 2, "viewer": 1}[role]


async def test_a_role_lowered_after_the_check_is_refused_inside_the_write(panel_app, http, clock, superuser_conn) -> None:
    """The service re-reads the role in its own transaction: a stale principal cannot write."""
    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    stale = TenantPrincipal(None, editor.user_id, editor.public_id, iid, pid, "editor")  # type: ignore[arg-type]
    await superuser_conn.execute("UPDATE memberships SET role = 'viewer' WHERE user_id = $1", editor.user_id)
    with pytest.raises(ProblemError) as caught:
        await panel_app.state.bots.create(
            stale, name="X", slug=None, description="", topic_profile="", sample_questions=[], languages=["tr"],
            announcement_ttl_days=180, contact_info="", ip_hash=None,
        )
    assert (caught.value.status, caught.value.code) == (403, "forbidden")
    assert await bot_count(superuser_conn, iid) == 0


# --- creating and editing ----------------------------------------------------------------------------------


async def test_create_derives_a_turkish_aware_slug_and_audits(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    created = await create(http, pid, owner, sample_questions=["Yaz okulu ne zaman?"], languages=["tr", "en"])
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["slug"] == "ogrenci-isleri-asistani"
    assert body["status"] == "draft" and body["content_version"] == 0 and body["published_version"] is None
    assert body["settings"] == {"announcement_ttl_days": 180, "contact_info": "", "top_k": None}
    assert body["languages"] == ["tr", "en"]
    assert ("bot.created", "user", body["id"]) in await audit(superuser_conn, iid)
    # A chosen slug already used in this institution is a conflict; elsewhere it is free.
    again = await create(http, pid, owner, slug=body["slug"])
    assert_problem(again, 409)
    assert again.json()["code"] == "slug_taken"
    other_iid, other_pid = await new_institution(superuser_conn)
    other = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    assert (await create(http, other_pid, other)).status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {"name": "   "},
        {"name": "Asistan\u202e"},  # bidi override
        {"name": "Asis\u200btan"},  # zero-width space
        {"name": "Satır\nsonu"},
        {"name": "Asistan", "slug": "Büyük"},
        {"name": "Asistan", "slug": "-dash"},
        {"name": "Asistan", "slug": "a" * 64},
        {"name": "Asistan", "slug": "a--b"},  # one dash between words
        {"name": "Asistan", "languages": []},
        {"name": "Asistan", "languages": ["tr", "tr"]},
        {"name": "Asistan", "languages": ["de"]},
        {"name": "Asistan", "sample_questions": ["?"]},
        {"name": "Asistan", "sample_questions": ["Soru nedir?"] * 9},
        {"name": "Asistan", "settings": {"announcement_ttl_days": 0}},
        {"name": "Asistan", "settings": {"contact_info": "x\u0000y"}},
        {"name": "Asistan", "status": "published"},  # not settable here
        {"name": "Asistan", "content_version": 7},
    ],
)
async def test_invalid_bots_are_refused(panel_app, http, clock, superuser_conn, body) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    response = await req(http, "POST", f"/{pid}/bots", owner, body)
    assert response.status_code in (400, 422), response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert await bot_count(superuser_conn, iid) == 0


async def test_update_changes_only_what_was_sent_and_audits_the_fields(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner, description="Eski", settings={"contact_info": "ogrenci@uni.edu.tr"})).json()
    taken = (await create(http, pid, owner, name="Kütüphane")).json()
    patched = await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, {"name": "Öğrenci Asistanı", "settings": {"announcement_ttl_days": 90}})
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["name"] == "Öğrenci Asistanı" and body["slug"] == bot["slug"] and body["description"] == "Eski"
    assert body["settings"] == {"announcement_ttl_days": 90, "contact_info": "ogrenci@uni.edu.tr", "top_k": None}
    # Sending the current values changes nothing and writes no audit entry.
    assert (await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, {"description": "Eski"})).status_code == 200
    assert await audit_metadata(superuser_conn, iid, "bot.updated") == [{"name": True, "settings": True}]
    clash = await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, {"slug": taken["slug"]})
    assert clash.json()["code"] == "slug_taken"
    assert (await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, {"slug": bot["slug"]})).status_code == 200


async def test_the_institution_bot_cap_holds(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    for n in range(MAX_BOTS_PER_INSTITUTION - 1):
        await superuser_conn.execute(
            "INSERT INTO bots (id, public_id, institution_id, name, slug) VALUES ($1, $2, $3, $4, $5)",
            uuid.uuid4(), public("bot"), iid, f"bot {n}", f"bot-{n}",
        )
    assert (await create(http, pid, owner)).status_code == 201
    over = await create(http, pid, owner, slug="one-too-many")
    assert_problem(over, 409)
    assert over.json()["code"] == "bot_limit_reached"


async def test_bot_list_pages_with_a_bound_cursor(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    made = [(await create(http, pid, owner, name=f"Asistan {n}")).json()["id"] for n in range(3)]
    first = (await req(http, "GET", f"/{pid}/bots?limit=2", owner)).json()
    second = (await req(http, "GET", f"/{pid}/bots?limit=2&cursor={first['next_cursor']}", owner)).json()
    assert [b["id"] for b in first["items"] + second["items"]] == made
    assert second["next_cursor"] is None
    assert_problem(await req(http, "GET", f"/{pid}/bots?cursor=forged", owner), 400)


# --- deleting (SEC-045, API-061) ---------------------------------------------------------------------------


async def test_delete_needs_a_recent_totp_and_the_typed_name_and_takes_the_content(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    seeded = await seed_content(superuser_conn, iid, "Silinecek")
    keep = await seed_content(superuser_conn, iid, "Kalacak")
    name = await superuser_conn.fetchval("SELECT name FROM bots WHERE id = $1", seeded.bot)
    path = f"/{pid}/bots/{seeded.bot_public}/delete"

    clock.advance(timedelta(minutes=11))
    stale = await req(http, "POST", path, owner, {"confirm_name": name})
    assert_problem(stale, 403)
    assert stale.json()["code"] == "step_up_required"
    assert (await mfa_post(http, "/step-up", owner.access, {"code": code_now(owner.secret, clock)})).status_code == 204
    assert_problem(await req(http, "POST", path, owner, {"confirm_name": "yanlış ad"}), 400)
    assert await bot_count(superuser_conn, iid) == 2

    assert (await req(http, "POST", path, owner, {"confirm_name": f"  {name} "})).status_code == 204
    for table in ("sources", "documents", "document_versions", "chunks", "jobs"):
        assert await superuser_conn.fetchval(f"SELECT count(*) FROM {table} WHERE institution_id = $1", iid) == 1, table  # noqa: S608
    assert await superuser_conn.fetchval("SELECT count(*) FROM chunks WHERE bot_id = $1", keep.bot) == 1
    assert await audit_metadata(superuser_conn, iid, "bot.deleted") == [{"status": "draft", "files": 1}]
    assert_problem(await req(http, "GET", f"/{pid}/bots/{seeded.bot_public}", owner), 404)


async def test_foreign_and_malformed_bot_ids_are_404(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, _ = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    foreign = await seed_content(superuser_conn, other_iid, "Yabanci")
    for bot_id in (foreign.bot_public, "bot_x", "inst_0000000000000000000000", "bot_0000000000000000000000"):
        assert_problem(await req(http, "GET", f"/{pid}/bots/{bot_id}", owner), 404)
        assert_problem(await req(http, "PATCH", f"/{pid}/bots/{bot_id}", owner, {"description": "x"}), 404)
    assert await superuser_conn.fetchval("SELECT description FROM bots WHERE id = $1", foreign.bot) == ""


# --- support staff (SEC-050, SEC-051) ----------------------------------------------------------------------


async def test_staff_read_bots_only_under_a_grant(panel_app, http, clock, superuser_conn, gate_open) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    staff = await make_staff(panel_app, http, clock, superuser_conn, role="support")
    made = (await create(http, pid, owner)).json()
    assert_problem(await staff_get(http, staff, f"/institutions/{pid}/bots"), 404)
    assert (await grant(http, owner, pid, staff, scope="metadata")).status_code == 201
    listed = await staff_get(http, staff, f"/institutions/{pid}/bots")
    assert listed.status_code == 200, listed.text
    assert [b["id"] for b in listed.json()["items"]] == [made["id"]]
    accessed = await audit_metadata(superuser_conn, iid, "support.accessed")
    assert accessed[-1]["resource"] == "bots" and accessed[-1]["scope"] == "metadata"


# --- review findings (regressions) -------------------------------------------------------------------------


async def test_a_patch_of_every_field_at_once_is_saved_and_audited(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    everything = {
        "name": "Yeni Ad", "slug": "yeni-ad", "description": "Açıklama", "topic_profile": "Konu",
        "sample_questions": ["Kayıt ne zaman?"], "languages": ["en"],
        "settings": {"announcement_ttl_days": 30, "contact_info": "bilgi@uni.edu.tr"},
    }
    patched = await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, everything)
    assert patched.status_code == 200, patched.text
    fields = ("description", "languages", "name", "sample_questions", "settings", "slug", "topic_profile")
    assert await audit_metadata(superuser_conn, iid, "bot.updated") == [dict.fromkeys(fields, True)]


async def test_settings_keys_owned_elsewhere_survive_an_update(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    await superuser_conn.execute(
        """UPDATE bots SET settings = settings || '{"top_k": 8, "shared_collections": ["kvkk"]}'::jsonb WHERE public_id = $1""", bot["id"]
    )
    assert (await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, {"settings": {"contact_info": "x@uni.edu.tr"}})).status_code == 200
    stored = json.loads(await superuser_conn.fetchval("SELECT settings FROM bots WHERE public_id = $1", bot["id"]))
    assert stored == {"top_k": 8, "shared_collections": ["kvkk"], "announcement_ttl_days": 180, "contact_info": "x@uni.edu.tr"}


async def test_a_derived_slug_never_fails_a_valid_name(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    slugs = [(await create(http, pid, owner, name=name)).json()["slug"] for name in ("Öğrenci İşleri", "Ogrenci Isleri", "ÖĞRENCİ İŞLERİ", "Ω", "!!!")]
    assert slugs == ["ogrenci-isleri", "ogrenci-isleri-2", "ogrenci-isleri-3", "bot", "bot-2"]
    # A slug the caller chose is never renumbered: a clash is theirs to resolve.
    assert (await create(http, pid, owner, name="X", slug="bot")).json()["code"] == "slug_taken"


async def test_pasted_multiline_text_keeps_tabs_and_normalizes_line_ends(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    created = await create(http, pid, owner, topic_profile="MADDE 1\r\n\tfıkra \rson")
    assert created.status_code == 201, created.text
    assert created.json()["topic_profile"] == "MADDE 1\n\tfıkra \nson"
    assert_problem(await create(http, pid, owner, name="Ad \t sekmeli"), 400)  # single-line fields stay strict


async def test_settings_a_service_did_not_write_read_as_defaults(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    await superuser_conn.execute(
        """UPDATE bots SET settings = '{"announcement_ttl_days": null, "contact_info": 5}'::jsonb WHERE public_id = $1""", bot["id"]
    )
    listed = await req(http, "GET", f"/{pid}/bots", owner)
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"][0]["settings"] == {"announcement_ttl_days": 180, "contact_info": "", "top_k": None}


async def test_answer_shaping_changes_retire_the_cache(panel_app, http, clock, superuser_conn) -> None:
    # covers: RAG-072
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()

    async def version() -> int:
        return await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot["id"])

    start = await version()
    for body in ({"description": "Yeni açıklama"}, {"settings": {"contact_info": "x@uni.edu.tr"}}, {"sample_questions": ["Staj?"]}):
        assert (await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, body)).status_code == 200
    assert await version() == start  # description, contact (refusals are never cached), samples: answers stay
    steps = [
        {"name": "Yeni Ad"},  # the answer prompt names the bot
        {"topic_profile": "Yalnız staj soruları."},
        {"languages": ["tr", "en"]},
        {"settings": {"announcement_ttl_days": 45}},
    ]
    for n, body in enumerate(steps, 1):
        assert (await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, body)).status_code == 200
        assert await version() == start + n, body
    assert (await req(http, "PATCH", f"/{pid}/bots/{bot['id']}", owner, steps[-1])).status_code == 200
    assert await version() == start + len(steps)  # the same value again: no change


# --- top_k (ARC-042) and the owner's manual publish/pause (#107) --------------------------------------------


async def test_top_k_is_set_kept_and_reset_and_retires_the_cache(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner, settings={"top_k": 5})).json()
    assert bot["settings"]["top_k"] == 5
    path = f"/{pid}/bots/{bot['id']}"

    async def stored() -> dict:
        return json.loads(await superuser_conn.fetchval("SELECT settings FROM bots WHERE public_id = $1", bot["id"]))

    async def version() -> int:
        return await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot["id"])

    start = await version()
    kept = await req(http, "PATCH", path, owner, {"settings": {"contact_info": "x@uni.edu.tr"}})
    assert kept.json()["settings"]["top_k"] == 5 and await version() == start  # absent: unchanged
    assert (await req(http, "PATCH", path, owner, {"settings": {"top_k": 9}})).json()["settings"]["top_k"] == 9
    assert await version() == start + 1  # how many passages an answer uses: cached answers go
    reset = await req(http, "PATCH", path, owner, {"settings": {"top_k": None}})
    assert reset.json()["settings"]["top_k"] is None
    assert "top_k" not in await stored() and await version() == start + 2
    for wrong in (3, 11, True, 4.5):
        assert_problem(await req(http, "PATCH", path, owner, {"settings": {"top_k": wrong}}), 422)


async def publish(http, pid: str, bot: str, who: Member, reason: str = "Kaynaklar elle kontrol edildi.") -> httpx.Response:
    return await req(http, "POST", f"/{pid}/bots/{bot}/publish", who, {"reason": reason})


async def pause(http, pid: str, bot: str, who: Member, reason: str = "Yanlış duyuru düzeltiliyor.") -> httpx.Response:
    return await req(http, "POST", f"/{pid}/bots/{bot}/pause", who, {"reason": reason})


async def test_an_owner_publishes_through_the_gate_and_pauses_with_a_reason(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    await superuser_conn.execute("UPDATE bots SET content_version = 7 WHERE public_id = $1", bot["id"])
    await seed_gate_run(superuser_conn, bot["id"], clock())

    assert_problem(await pause(http, pid, bot["id"], owner), 409)  # a draft is not live
    published = await publish(http, pid, bot["id"], owner, "  Kaynaklar elle\r\nkontrol edildi.  ")
    assert published.status_code == 200, published.text
    assert (published.json()["status"], published.json()["published_version"]) == ("published", 7)
    assert (await publish(http, pid, bot["id"], owner)).json()["code"] == "invalid_transition"
    assert (await pause(http, pid, bot["id"], owner)).json()["status"] == "paused"
    assert (await publish(http, pid, bot["id"], owner)).json()["status"] == "published"

    changes = (await req(http, "GET", f"/{pid}/bots/{bot['id']}/status-changes", owner)).json()["items"]
    assert [(c["status"], c["content_version"], c["actor_id"]) for c in changes] == [
        ("published", 7, owner.public_id), ("paused", 7, owner.public_id), ("published", 7, owner.public_id)
    ]
    assert changes[-1]["reason"] == "Kaynaklar elle\nkontrol edildi."
    # The audit chain records the event, never the owner's text.
    assert await audit_metadata(superuser_conn, iid, "bot.published") == [
        {"from": "draft", "gate": "passed"}, {"from": "paused", "gate": "passed"}
    ]
    assert await audit_metadata(superuser_conn, iid, "bot.paused") == [{"from": "published", "manual": True}]


async def publish_body(http, pid: str, bot: str, who: Member, body: dict) -> httpx.Response:
    return await req(http, "POST", f"/{pid}/bots/{bot}/publish", who, body)


async def test_a_publish_needs_a_fresh_gate_run_of_the_current_content(panel_app, http, clock, superuser_conn) -> None:
    # covers: EVL-050, EVL-053
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()

    def code(response: httpx.Response) -> str:
        assert_problem(response, 409)
        return response.json()["code"]

    assert code(await publish(http, pid, bot["id"], owner)) == "gate_required"  # no run at all
    version = await superuser_conn.fetchval("SELECT content_version FROM bots WHERE public_id = $1", bot["id"])
    await seed_gate_run(superuser_conn, bot["id"], clock() - timedelta(hours=24, seconds=1))  # too old
    await seed_gate_run(superuser_conn, bot["id"], clock(), content_version=version - 1)  # older content
    await seed_gate_run(superuser_conn, bot["id"], clock(), gate_version=0)  # an older gate
    await seed_gate_run(superuser_conn, bot["id"], None, outcome=None, job_state="evaluating")  # still running
    await seed_gate_run(superuser_conn, bot["id"], None, outcome=None, job_state="failed", error_code="budget_exhausted")
    assert code(await publish(http, pid, bot["id"], owner)) == "gate_required"
    assert await superuser_conn.fetchval("SELECT status FROM bots WHERE public_id = $1", bot["id"]) == "draft"

    run = await seed_gate_run(superuser_conn, bot["id"], clock() - timedelta(hours=23))
    done = await publish_body(http, pid, bot["id"], owner, {})  # passed: no reason needed
    assert done.status_code == 200, done.text
    row = await superuser_conn.fetchrow(
        "SELECT c.reason, c.override, g.public_id FROM bot_status_changes c JOIN gate_runs g ON g.id = c.gate_run_id"
        " WHERE c.institution_id = $1",
        iid,
    )
    assert (row["reason"], row["override"], row["public_id"]) == (None, False, run)
    changes = (await req(http, "GET", f"/{pid}/bots/{bot['id']}/status-changes", owner)).json()["items"]
    assert [(c["reason"], c["gate"]) for c in changes] == [(None, "passed")]


async def test_a_failed_gate_publishes_only_by_an_owners_override_with_a_reason(panel_app, http, clock, superuser_conn) -> None:
    # covers: EVL-052
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    run = await seed_gate_run(superuser_conn, bot["id"], clock() - timedelta(minutes=5), outcome="overridable")

    refused = await publish(http, pid, bot["id"], owner)
    assert_problem(refused, 409)
    assert refused.json()["code"] == "gate_failed"
    assert_problem(await publish_body(http, pid, bot["id"], owner, {"override_run_id": run}), 400)  # no reason
    assert_problem(await publish_body(http, pid, bot["id"], owner, {"override_run_id": run, "reason": "kısa"}), 422)
    reason = "Eksik içerik bu hafta tamamlanacak."
    newer = await seed_gate_run(superuser_conn, bot["id"], clock(), outcome="overridable")
    unseen = await publish_body(http, pid, bot["id"], owner, {"override_run_id": run, "reason": reason})
    assert_problem(unseen, 409)  # the owner read the older result, not this one
    assert unseen.json()["code"] == "gate_changed"
    done = await publish_body(http, pid, bot["id"], owner, {"override_run_id": newer, "reason": reason})
    assert done.status_code == 200, done.text
    changes = (await req(http, "GET", f"/{pid}/bots/{bot['id']}/status-changes", owner)).json()["items"]
    assert [(c["reason"], c["gate"]) for c in changes] == [(reason, "overridden")]
    assert await audit_metadata(superuser_conn, iid, "bot.published") == [{"from": "draft", "gate": "overridden"}]
    assert (await pause(http, pid, bot["id"], owner)).json()["status"] == "paused"


async def test_failed_attacks_are_never_overridden(panel_app, http, clock, superuser_conn) -> None:
    # covers: EVL-052
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    run = await seed_gate_run(superuser_conn, bot["id"], clock(), outcome="failed")
    for body in ({}, {"override_run_id": run, "reason": "Saldırı sonuçlarını kabul ediyoruz."}):
        refused = await publish_body(http, pid, bot["id"], owner, body)
        assert_problem(refused, 409)
        assert refused.json()["code"] == "gate_security_failed"
    assert await superuser_conn.fetchval("SELECT count(*) FROM bot_status_changes WHERE institution_id = $1", iid) == 0


async def test_an_override_of_a_result_a_newer_pass_replaced_says_so(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    read = await seed_gate_run(superuser_conn, bot["id"], clock() - timedelta(minutes=5), outcome="overridable")
    await seed_gate_run(superuser_conn, bot["id"], clock())
    refused = await publish_body(http, pid, bot["id"], owner, {"override_run_id": read, "reason": "Eksik içerik biliniyor."})
    assert_problem(refused, 409)
    assert refused.json()["code"] == "gate_changed"


async def test_a_passed_gate_has_nothing_to_override(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    run = await seed_gate_run(superuser_conn, bot["id"], clock())
    body = {"override_run_id": run, "reason": "Yine de geçersiz kılıyoruz."}
    assert_problem(await publish_body(http, pid, bot["id"], owner, body), 400)
    assert await superuser_conn.fetchval("SELECT status FROM bots WHERE public_id = $1", bot["id"]) == "draft"


@pytest.mark.parametrize("role", ["editor", "viewer"])
async def test_only_an_owner_changes_a_bots_status(panel_app, http, clock, superuser_conn, role) -> None:
    # covers: API-060
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    caller = await join(panel_app, http, clock, superuser_conn, iid, role)
    bot = (await create(http, pid, owner)).json()
    await seed_gate_run(superuser_conn, bot["id"], clock())
    assert_problem(await publish(http, pid, bot["id"], caller), 403)
    assert (await publish(http, pid, bot["id"], owner)).status_code == 200
    assert_problem(await pause(http, pid, bot["id"], caller), 403)
    assert await superuser_conn.fetchval("SELECT status FROM bots WHERE public_id = $1", bot["id"]) == "published"
    assert (await req(http, "GET", f"/{pid}/bots/{bot['id']}/status-changes", caller)).status_code == 200


async def test_publishing_needs_a_recent_totp_but_pausing_does_not(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    await seed_gate_run(superuser_conn, bot["id"], clock())
    assert (await publish(http, pid, bot["id"], owner)).status_code == 200  # the sign-in's TOTP is recent
    clock.advance(timedelta(minutes=11))
    assert (await pause(http, pid, bot["id"], owner)).json()["status"] == "paused"  # quick in an incident
    stale = await publish(http, pid, bot["id"], owner)
    assert_problem(stale, 403)
    assert stale.json()["code"] == "step_up_required"
    assert (await mfa_post(http, "/step-up", owner.access, {"code": code_now(owner.secret, clock)})).status_code == 204
    assert (await publish(http, pid, bot["id"], owner)).json()["status"] == "published"


@pytest.mark.parametrize(
    ("reason", "status"), [("kısa", 422), ("x" * 501, 422), ("Gerekçe\u202eters yazı", 400), (" " * 12, 400)]
)
async def test_a_status_change_needs_a_real_reason(panel_app, http, clock, superuser_conn, reason, status) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    assert_problem(await publish(http, pid, bot["id"], owner, reason), status)
    assert await superuser_conn.fetchval("SELECT count(*) FROM bot_status_changes WHERE institution_id = $1", iid) == 0


async def test_a_role_lowered_after_the_check_cannot_publish(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    await join(panel_app, http, clock, superuser_conn, iid, "owner")  # the last owner cannot be lowered
    bot = (await create(http, pid, owner)).json()
    stale = TenantPrincipal(None, owner.user_id, owner.public_id, iid, pid, "owner")  # type: ignore[arg-type]
    await superuser_conn.execute("UPDATE memberships SET role = 'editor' WHERE user_id = $1", owner.user_id)
    with pytest.raises(ProblemError) as caught:
        await panel_app.state.bots.set_status(stale, bot["id"], "published", "Kaynaklar kontrol edildi.", ip_hash=None)
    assert (caught.value.status, caught.value.code) == (403, "forbidden")
    assert await superuser_conn.fetchval("SELECT status FROM bots WHERE public_id = $1", bot["id"]) == "draft"




async def test_a_fresh_pass_is_not_hidden_by_a_later_borderline_run(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot = (await create(http, pid, owner)).json()
    await seed_gate_run(superuser_conn, bot["id"], clock() - timedelta(hours=2))
    await seed_gate_run(superuser_conn, bot["id"], clock() - timedelta(hours=1), outcome="overridable")
    done = await req(http, "POST", f"/{pid}/bots/{bot['id']}/publish", owner, {})
    assert done.status_code == 200, done.text
    changes = (await req(http, "GET", f"/{pid}/bots/{bot['id']}/status-changes", owner)).json()["items"]
    assert [c["gate"] for c in changes] == ["passed"]
