# covers: SEC-090, SEC-092, SEC-064, API-051, API-061, SEC-002
"""Widgets: panel management, the publishable key, the public config (#93)."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from app.services.widgets.keys import well_formed
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]

ORIGIN = "https://embed.ytu.edu.tr"


async def create(http, pid: str, who, **body) -> httpx.Response:
    return await req(http, "POST", f"/{pid}/widgets", who, {"name": "Ana sayfa", **body})


async def bot(http, pid: str, who, name: str, *, published: bool, superuser_conn) -> str:
    response = await req(http, "POST", f"/{pid}/bots", who, {"name": name, "sample_questions": ["Soru bir?", "Soru iki?", "Soru üç?", "Soru dört?"]})
    assert response.status_code == 201, response.text
    bot_id = response.json()["id"]
    if published:
        await superuser_conn.execute("UPDATE bots SET status = 'published' WHERE public_id = $1", bot_id)
    return bot_id


async def config(http, widget_id: str) -> httpx.Response:
    return await http.get(f"/v1/widget/{widget_id}/config")


async def stored(superuser_conn, widget_id: str):
    return await superuser_conn.fetchrow("SELECT * FROM widgets WHERE public_id = $1", widget_id)


# --- role matrix and key ------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "editor", "viewer"])
async def test_role_matrix_for_widgets(panel_app, http, clock, superuser_conn, role) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    caller = owner if role == "owner" else await join(panel_app, http, clock, superuser_conn, iid, role)
    existing = (await create(http, pid, owner)).json()["widget"]["id"]
    writer = role in ("owner", "editor")

    def expect(response: httpx.Response, ok: int) -> None:
        if writer:
            assert response.status_code == ok, response.text
        else:
            assert_problem(response, 403)

    assert (await req(http, "GET", f"/{pid}/widgets", caller)).status_code == 200
    assert (await req(http, "GET", f"/{pid}/widgets/{existing}", caller)).status_code == 200
    expect(await create(http, pid, caller, name="Yeni"), 201)
    expect(await req(http, "PATCH", f"/{pid}/widgets/{existing}", caller, {"direct_access": True}), 200)
    expect(await req(http, "POST", f"/{pid}/widgets/{existing}/rotate-key", caller), 200)
    expect(await req(http, "POST", f"/{pid}/widgets/{existing}/delete", caller, {"confirm_name": "Ana sayfa"}), 204)


async def test_the_key_is_shown_once_and_stored_as_an_hmac(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    created = (await create(http, pid, owner)).json()
    key, widget = created["key"], created["widget"]
    assert well_formed(key) and key.startswith("pk_test_")
    assert widget["key_prefix"] == key[:12]
    row = await stored(superuser_conn, widget["id"])
    assert len(row["key_hash"]) == 32 and key.encode() not in bytes(row["key_hash"])
    assert panel_app.state.widgets._keys.digest(key) == bytes(row["key_hash"])
    for response in (
        await req(http, "GET", f"/{pid}/widgets/{widget['id']}", owner),
        await req(http, "GET", f"/{pid}/widgets", owner),
    ):
        assert key not in response.text
    audit_rows = await superuser_conn.fetch("SELECT metadata, target FROM audit_log WHERE institution_id = $1", iid)
    assert all(key not in json.dumps(dict(r)) for r in audit_rows)


async def test_a_rotation_replaces_the_key_at_once(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    created = (await create(http, pid, owner)).json()
    rotated = (await req(http, "POST", f"/{pid}/widgets/{created['widget']['id']}/rotate-key", owner)).json()
    assert rotated["key"] != created["key"] and well_formed(rotated["key"])
    row = await stored(superuser_conn, created["widget"]["id"])
    keys = panel_app.state.widgets._keys
    assert bytes(row["key_hash"]) == keys.digest(rotated["key"]) != keys.digest(created["key"])
    found = await superuser_conn.fetch("SELECT * FROM widget_lookup_key($1)", keys.digest(created["key"]))
    assert found == []
    assert len(await superuser_conn.fetch("SELECT * FROM widget_lookup_key($1)", keys.digest(rotated["key"]))) == 1


# --- fields ----------------------------------------------------------------------------------------------


async def test_origins_are_stored_canonical(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    response = await create(
        http, pid, owner, allowed_origins=["HTTPS://WWW.YTU.EDU.TR", "https://ogrenci.ytu.edu.tr:443", "https://a.ytu.edu.tr:8443"]
    )
    assert response.status_code == 201, response.text
    assert response.json()["widget"]["allowed_origins"] == [
        "https://www.ytu.edu.tr",
        "https://ogrenci.ytu.edu.tr",
        "https://a.ytu.edu.tr:8443",
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"allowed_origins": ["https://*.ytu.edu.tr"]},
        {"allowed_origins": ["https://www.ytu.edu.tr/sayfa"]},
        {"allowed_origins": ["https://www.ytu.edu.tr/"]},
        {"allowed_origins": ["http://www.ytu.edu.tr"]},
        {"allowed_origins": ["https://user@www.ytu.edu.tr"]},
        {"allowed_origins": ["https://www.ytu.edu.tr?x=1"]},
        {"allowed_origins": ["javascript:alert(1)"]},
        {"allowed_origins": ["https://www.ytu.edu.tr", "https://WWW.ytu.edu.tr"]},
        {"allowed_origins": ["*"]},
        {"privacy_url": "http://www.ytu.edu.tr/kvkk"},
        {"privacy_url": "javascript:alert(1)"},
        {"privacy_url": "https://u:p@www.ytu.edu.tr/kvkk"},
        {"theme": {"primary_color": "#FFFF00"}},
        {"theme": {"primary_color": "#777777"}},  # 4.48:1 on white
        {"theme": {"primary_color": "red"}},
        {"usage_limit": {"question_allowance": 51}},
        {"usage_limit": {"question_window_hours": 25}},
        {"name": "Ad‮"},
    ],
)
async def test_invalid_widgets_are_refused(panel_app, http, clock, superuser_conn, body) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    response = await create(http, pid, owner, **body)
    assert response.status_code in (400, 422), response.text
    assert await superuser_conn.fetchval("SELECT count(*) FROM widgets WHERE institution_id = $1", iid) == 0


async def test_local_http_origins_only_in_local_and_test(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    response = await create(http, pid, owner, allowed_origins=["http://localhost:5173"])
    assert response.status_code == 201
    assert_problem(await create(http, pid, owner, name="B", allowed_origins=["http://evil.example:5173"]), 400)


async def test_bots_must_be_the_institutions_own(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    stranger = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    foreign = await bot(http, other_pid, stranger, "Yabancı", published=True, superuser_conn=superuser_conn)
    assert_problem(await create(http, pid, owner, bot_ids=[foreign]), 404)
    mine = await bot(http, pid, owner, "Benim", published=True, superuser_conn=superuser_conn)
    assert_problem(await create(http, pid, owner, bot_ids=[mine, mine]), 400)
    ok = await create(http, pid, owner, bot_ids=[mine])
    assert ok.json()["widget"]["bot_ids"] == [mine]


async def test_foreign_and_malformed_widget_ids_are_404(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    stranger = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    theirs = (await create(http, other_pid, stranger)).json()["widget"]["id"]
    for path in (f"/{pid}/widgets/{theirs}", f"/{pid}/widgets/wdg_x", f"/{pid}/widgets/bot_{'a' * 22}"):
        assert_problem(await req(http, "GET", path, owner), 404)
    assert_problem(await req(http, "PATCH", f"/{pid}/widgets/{theirs}", owner, {"name": "x"}), 404)
    assert_problem(await req(http, "POST", f"/{pid}/widgets/{theirs}/rotate-key", owner), 404)


async def test_update_changes_and_audits_only_what_changed(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    a = await bot(http, pid, owner, "A", published=True, superuser_conn=superuser_conn)
    b = await bot(http, pid, owner, "B", published=True, superuser_conn=superuser_conn)
    wid = (await create(http, pid, owner, bot_ids=[a, b])).json()["widget"]["id"]
    response = await req(
        http, "PATCH", f"/{pid}/widgets/{wid}", owner,
        {"bot_ids": [b, a], "theme": {"primary_color": "#000000", "position": "left"}, "name": "Ana sayfa"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["bot_ids"] == [b, a] and body["theme"]["position"] == "left"
    rows = await superuser_conn.fetch(
        "SELECT metadata FROM audit_log WHERE institution_id = $1 AND action = 'widget.updated'", iid
    )
    assert [json.loads(r["metadata"]) for r in rows] == [{"bots": True, "theme": True}]
    await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"bot_ids": [b, a]})
    assert await superuser_conn.fetchval(
        "SELECT count(*) FROM audit_log WHERE institution_id = $1 AND action = 'widget.updated'", iid
    ) == 1


async def test_delete_needs_the_typed_name_and_keeps_conversations(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    bot_public = await bot(http, pid, owner, "A", published=True, superuser_conn=superuser_conn)
    wid = (await create(http, pid, owner, bot_ids=[bot_public])).json()["widget"]["id"]
    widget_uuid = (await stored(superuser_conn, wid))["id"]
    bot_uuid = await superuser_conn.fetchval("SELECT id FROM bots WHERE public_id = $1", bot_public)
    conversation = uuid.uuid4()
    await superuser_conn.execute(
        "INSERT INTO conversations (id, public_id, institution_id, bot_id, widget_id, channel, anon_subject_hash, expires_at)"
        " VALUES ($1, $2, $3, $4, $5, 'widget', $6, now() + interval '1 day')",
        conversation, "cnv_" + "a" * 22, iid, bot_uuid, widget_uuid, "0" * 64,
    )
    assert_problem(await req(http, "POST", f"/{pid}/widgets/{wid}/delete", owner, {"confirm_name": "Başka"}), 400)
    assert (await req(http, "POST", f"/{pid}/widgets/{wid}/delete", owner, {"confirm_name": "Ana sayfa"})).status_code == 204
    assert await stored(superuser_conn, wid) is None
    row = await superuser_conn.fetchrow("SELECT widget_id, institution_id FROM conversations WHERE id = $1", conversation)
    assert row["widget_id"] is None and row["institution_id"] == iid


async def test_the_widget_count_per_institution_is_capped(panel_app, http, clock, superuser_conn) -> None:
    from app.services.widgets.service import MAX_WIDGETS_PER_INSTITUTION

    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    for n in range(MAX_WIDGETS_PER_INSTITUTION):
        assert (await create(http, pid, owner, name=f"W{n}")).status_code == 201
    assert_problem(await create(http, pid, owner, name="Fazla"), 409)


async def test_widget_list_pages_with_a_bound_cursor(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    _, other_pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    for n in range(3):
        await create(http, pid, owner, name=f"W{n}")
    first = (await req(http, "GET", f"/{pid}/widgets?limit=2", owner)).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    second = (await req(http, "GET", f"/{pid}/widgets?limit=2&cursor={first['next_cursor']}", owner)).json()
    assert [w["name"] for w in first["items"] + second["items"]] == ["W0", "W1", "W2"]
    assert_problem(await req(http, "GET", f"/{pid}/widgets?cursor=garbage", owner), 400)


# --- public config ---------------------------------------------------------------------------------------


async def test_public_config_shows_only_published_bots_in_order_and_nothing_secret(
    panel_app, http, clock, superuser_conn
) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    draft = await bot(http, pid, owner, "Taslak", published=False, superuser_conn=superuser_conn)
    first = await bot(http, pid, owner, "Yurt", published=True, superuser_conn=superuser_conn)
    second = await bot(http, pid, owner, "Erasmus", published=True, superuser_conn=superuser_conn)
    created = (
        await create(
            http, pid, owner, bot_ids=[second, draft, first], allowed_origins=[ORIGIN],
            privacy_url="https://www.ytu.edu.tr/kvkk", usage_limit={"question_allowance": 5},
        )
    ).json()
    response = await config(http, created["widget"]["id"])
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "public, max-age=60"
    body = response.json()
    assert [b["name"] for b in body["bots"]] == ["Erasmus", "Yurt"]
    assert all(len(b["sample_questions"]) == 3 for b in body["bots"])
    assert body["privacy_url"] == "https://www.ytu.edu.tr/kvkk" and body["languages"] == ["tr"]
    assert body["theme"]["on_primary"] == "#FFFFFF"
    assert set(body) == {"id", "name", "theme", "privacy_url", "auto_routing", "direct_access", "languages", "bots", "human_check"}
    text = response.text
    for secret in (created["key"], created["widget"]["key_prefix"], ORIGIN, str(iid), pid, "question_allowance"):
        assert secret not in text


async def test_public_config_is_one_404_for_unknown_disabled_and_suspended(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    disabled = (await create(http, pid, owner, name="Kapalı")).json()["widget"]["id"]
    await req(http, "PATCH", f"/{pid}/widgets/{disabled}", owner, {"status": "disabled"})
    suspended_iid, suspended_pid = await new_institution(superuser_conn)
    other = await join(panel_app, http, clock, superuser_conn, suspended_iid, "owner")
    paused = (await create(http, suspended_pid, other)).json()["widget"]["id"]
    await superuser_conn.execute("UPDATE institutions SET status = 'suspended' WHERE id = $1", suspended_iid)
    bodies = set()
    for wid in (disabled, paused, "wdg_" + "A" * 22, "wdg_x", "bot_" + "a" * 22):
        response = await config(http, wid)
        assert_problem(response, 404)
        body = response.json()
        body.pop("request_id", None)
        bodies.add(json.dumps(body, sort_keys=True))
    assert len(bodies) == 1


async def test_public_config_is_limited_per_address(panel_app, http, clock, superuser_conn) -> None:
    panel_app.state.settings = panel_app.state.settings.model_copy(update={"widget_config_ip_limit_per_minute": 2})
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    wid = (await create(http, pid, owner)).json()["widget"]["id"]
    assert (await config(http, wid)).status_code == 200
    assert (await config(http, wid)).status_code == 200
    limited = await config(http, wid)
    assert_problem(limited, 429)
    assert "retry-after" in limited.headers


async def test_widgets_are_fenced_by_rls(panel_app, http, clock, superuser_conn) -> None:
    from app.db import tenant_session
    from app.models import Widget, WidgetBot
    from sqlalchemy import select

    iid, pid = await new_institution(superuser_conn)
    other_iid, _ = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    a = await bot(http, pid, owner, "A", published=True, superuser_conn=superuser_conn)
    await create(http, pid, owner, bot_ids=[a])
    async with tenant_session(panel_app.state.db, other_iid) as s:
        assert (await s.execute(select(Widget.id))).all() == []
        assert (await s.execute(select(WidgetBot.widget_id))).all() == []
    async with tenant_session(panel_app.state.db, iid) as s:
        assert len((await s.execute(select(Widget.id))).all()) == 1


# --- review round 1 ----------------------------------------------------------------------------------------


async def test_a_partial_theme_or_limit_patch_keeps_the_other_keys(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    wid = (
        await create(
            http, pid, owner, theme={"primary_color": "#7A1F1F", "default_language": "en"},
            usage_limit={"question_allowance": 7, "question_window_hours": 3},
        )
    ).json()["widget"]["id"]
    body = (await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"theme": {"position": "left"}})).json()
    assert body["theme"] == {"primary_color": "#7A1F1F", "position": "left", "default_language": "en"}
    body = (await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"usage_limit": {"question_allowance": 5}})).json()
    assert {k: body["usage_limit"][k] for k in ("question_allowance", "question_window_hours")} == {"question_allowance": 5, "question_window_hours": 3}
    body = (await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"usage_limit": {"question_window_hours": None}})).json()
    assert {k: body["usage_limit"][k] for k in ("question_allowance", "question_window_hours")} == {"question_allowance": 5, "question_window_hours": None}
    assert_problem(await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"theme": {"primary_color": "#FFFF00"}}), 400)


@pytest.mark.parametrize("action", ["create", "update", "rotate", "delete"])
async def test_a_role_lowered_after_the_check_is_refused_inside_the_write(panel_app, http, clock, superuser_conn, action) -> None:
    from app.errors import ProblemError
    from app.services.identity.members import TenantPrincipal
    from app.services.widgets.service import WidgetSpec

    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    wid = (await create(http, pid, editor)).json()["widget"]["id"]
    before = await stored(superuser_conn, wid)
    stale = TenantPrincipal(None, editor.user_id, editor.public_id, iid, pid, "editor")  # type: ignore[arg-type]
    await superuser_conn.execute("UPDATE memberships SET role = 'viewer' WHERE user_id = $1", editor.user_id)
    service = panel_app.state.widgets
    calls = {
        "create": lambda: service.create(stale, WidgetSpec(name="X"), ip_hash=None),
        "update": lambda: service.update(stale, wid, WidgetSpec(name="Y"), ip_hash=None),
        "rotate": lambda: service.rotate_key(stale, wid, ip_hash=None),
        "delete": lambda: service.delete(stale, wid, "Ana sayfa", ip_hash=None),
    }
    with pytest.raises(ProblemError) as caught:
        await calls[action]()
    assert (caught.value.status, caught.value.code) == (403, "forbidden")
    assert await superuser_conn.fetchval("SELECT count(*) FROM widgets WHERE institution_id = $1", iid) == 1
    assert dict(await stored(superuser_conn, wid)) == dict(before)


# --- review round 2 ----------------------------------------------------------------------------------------


async def test_a_stored_limit_over_a_lowered_cap_does_not_block_other_changes(panel_app, http, clock, superuser_conn) -> None:
    from dataclasses import replace

    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    wid = (await create(http, pid, owner, usage_limit={"question_allowance": 50})).json()["widget"]["id"]
    service = panel_app.state.widgets
    service._rules = replace(service._rules, max_allowance=30)
    response = await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"usage_limit": {"question_window_hours": 12}})
    assert response.status_code == 200, response.text
    # The caps travel with the widget, so the panel checks a value before sending it (#110 review round 2).
    assert response.json()["usage_limit"] == {
        "question_allowance": 30, "question_window_hours": 12,
        "max_question_allowance": 30, "max_question_window_hours": service.rules.max_window_hours,
    }
    assert_problem(await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"usage_limit": {"question_allowance": 31}}), 400)


def test_the_config_limit_leaves_room_for_a_campus_behind_nat() -> None:
    from app.config import Settings

    assert Settings.model_fields["widget_config_ip_limit_per_minute"].default >= 1000


# --- embed code and key rotation (#110) -----------------------------------------------------------


async def test_the_embed_code_uses_only_a_released_loader_and_the_link_needs_direct_access(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    # covers: API-033, API-070
    import app.routers.panel_widgets as routes

    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    created = (await create(http, pid, owner)).json()
    wid = created["widget"]["id"]
    chat = panel_app.state.settings.public_chat_origin

    monkeypatch.setattr(routes, "released_loader", lambda: None)
    body = (await req(http, "GET", f"/{pid}/widgets/{wid}/embed", owner)).json()
    assert body == {"widget_id": wid, "key_prefix": created["widget"]["key_prefix"], "loader": None, "hosted_url": None}
    assert created["key"] not in json.dumps(body)

    monkeypatch.setattr(routes, "released_loader", lambda: ("v2", "sha384-" + "A" * 64))
    await req(http, "PATCH", f"/{pid}/widgets/{wid}", owner, {"direct_access": True})
    body = (await req(http, "GET", f"/{pid}/widgets/{wid}/embed", owner)).json()
    assert body["loader"] == {"version": "v2", "script_url": f"{chat}/widget/v2/widget.js", "integrity": "sha384-" + "A" * 64}
    assert body["hosted_url"] == f"{chat}/w/{wid}"

    assert_problem(await req(http, "GET", f"/{pid}/widgets/{wid}/embed", viewer), 403)
    other_iid, other_pid = await new_institution(superuser_conn)
    stranger = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    assert_problem(await req(http, "GET", f"/{other_pid}/widgets/{wid}/embed", stranger), 404)


def test_the_released_loader_is_the_newest_pinned_version(tmp_path, monkeypatch) -> None:
    import app.routers.widget_loader as loader

    monkeypatch.setattr(loader, "loader_files", lambda: {"v1": (b"", "sha384-one"), "v2": (b"", "sha384-two"), "v10": (b"", "sha384-ten")})
    manifest = tmp_path / "manifest.json"
    monkeypatch.setattr(loader, "STATIC", tmp_path)

    def released(**flags: bool) -> tuple[str, str] | None:
        manifest.write_text(json.dumps({v: {"released": r} for v, r in flags.items()}), encoding="utf-8")
        return loader.released_loader()

    assert released(v1=False) is None
    assert released(v1=True, v2=False) == ("v1", "sha384-one")
    assert released(v1=True, v2=True, v10=True) == ("v10", "sha384-ten")  # numeric, not text order


async def test_rotating_the_key_needs_a_recent_totp(panel_app, http, clock, superuser_conn) -> None:
    # covers: SEC-045, SEC-090
    from datetime import timedelta

    from tests.test_panel_mfa import code_now, post as mfa_post

    iid, pid = await new_institution(superuser_conn)
    editor = await join(panel_app, http, clock, superuser_conn, iid, "editor")
    created = (await create(http, pid, editor)).json()
    path = f"/{pid}/widgets/{created['widget']['id']}/rotate-key"
    clock.advance(timedelta(minutes=11))
    stale = await req(http, "POST", path, editor)
    assert_problem(stale, 403)
    assert stale.json()["code"] == "step_up_required"
    # Refused: the old key is still the one stored.
    assert bytes((await stored(superuser_conn, created["widget"]["id"]))["key_hash"]) == panel_app.state.widgets._keys.digest(created["key"])
    assert (await mfa_post(http, "/step-up", editor.access, {"code": code_now(editor.secret, clock)})).status_code == 204
    rotated = await req(http, "POST", path, editor)
    assert rotated.status_code == 200 and rotated.json()["key"] != created["key"]
