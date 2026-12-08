# covers: ARC-030, API-006, SEC-045, SEC-049
"""The audit log screen end to end: owners list, filter and export; operators verify chains."""

from __future__ import annotations

import argparse
import csv
import io
import json
import uuid
from datetime import timedelta

import pytest

from tests.test_members import Member, add_membership, join, new_institution, req
from tests.test_panel_mfa import code_now, post as mfa_post
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]


async def append(superuser_conn, iid: uuid.UUID, action: str, actor: str | None = None, target: str | None = None, metadata: dict | None = None) -> None:
    await superuser_conn.execute(
        "INSERT INTO audit_log (id, institution_id, actor_type, actor_id, action, target, metadata, ip_hash)"
        " VALUES ($1, $2, 'user', $3, $4, $5, $6::jsonb, 'feedfacefeedface')",
        uuid.uuid4(), iid, actor, action, target, json.dumps(metadata or {}),
    )


async def all_items(http, owner: Member, pid: str, query: str = "", limit: int = 2) -> list[dict]:
    items, cursor = [], None
    for _ in range(100):  # a paging bug must fail the test, not hang it
        sep = "&" if query else ""
        page = await req(http, "GET", f"/{pid}/audit?{query}{sep}limit={limit}" + (f"&cursor={cursor}" if cursor else ""), owner)
        assert page.status_code == 200, page.text
        items += page.json()["items"]
        cursor = page.json()["next_cursor"]
        if cursor is None:
            return items
    raise AssertionError("the cursor never ran out")


@pytest.mark.parametrize("role", ["editor", "viewer"])
async def test_only_owners_read_the_audit_log(panel_app, http, clock, superuser_conn, role) -> None:
    iid, pid = await new_institution(superuser_conn)
    who = await join(panel_app, http, clock, superuser_conn, iid, role)
    assert_problem(await req(http, "GET", f"/{pid}/audit", who), 403)
    assert_problem(await req(http, "POST", f"/{pid}/audit/export", who, {}), 403)


async def test_another_institutions_log_is_never_visible(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    other_owner = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    await append(superuser_conn, iid, "member.removed", target="usr_" + "a" * 22)
    await append(superuser_conn, other_iid, "member.removed", target="usr_" + "b" * 22)
    assert_problem(await req(http, "GET", f"/{other_pid}/audit", owner), 404)
    mine = await all_items(http, owner, pid)
    assert [i["target"] for i in mine] == ["usr_" + "a" * 22]
    first = (await req(http, "GET", f"/{pid}/audit?limit=1", owner)).json()
    await append(superuser_conn, iid, "member.removed")
    # A cursor of one institution's list is refused on another's, even by its own owner.
    with_cursor = (await req(http, "GET", f"/{pid}/audit?limit=1", owner)).json()["next_cursor"]
    assert_problem(await req(http, "GET", f"/{other_pid}/audit?cursor={with_cursor}", other_owner), 400)
    assert first["items"]


async def test_list_filters_and_pages_newest_first(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    actor = "usr_" + "C" * 22
    for action in ("member.role_changed", "member.removed", "invite.created", "invite.revoked", "support.granted"):
        await append(superuser_conn, iid, action, actor=actor if action.startswith("invite") else None)
    everything = await all_items(http, owner, pid)
    indexes = [i["chain_index"] for i in everything]
    assert indexes == sorted(indexes, reverse=True) and len(indexes) == len(set(indexes)) == 5
    assert [i["action"] for i in await all_items(http, owner, pid, "action=member")] == ["member.removed", "member.role_changed"]
    assert [i["action"] for i in await all_items(http, owner, pid, "action=invite.created")] == ["invite.created"]
    assert {i["action"] for i in await all_items(http, owner, pid, f"actor={actor}")} == {"invite.created", "invite.revoked"}
    now = await superuser_conn.fetchval("SELECT max(created_at) FROM audit_log WHERE institution_id = $1", iid)
    later = (now + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    assert await all_items(http, owner, pid, f"since={later}") == []
    assert len(await all_items(http, owner, pid, f"until={later}")) == 5
    for bad in ("action=member.%25", "action=DROP", "actor=bob@example.edu.tr", f"since={later}&until=2000-01-01T00:00:00Z"):
        assert_problem(await req(http, "GET", f"/{pid}/audit?{bad}", owner), 400)


async def test_a_tampered_cursor_is_refused(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    for _ in range(3):
        await append(superuser_conn, iid, "member.removed")
    cursor = (await req(http, "GET", f"/{pid}/audit?limit=1", owner)).json()["next_cursor"]
    flipped = cursor[:-2] + ("A" if cursor[-2] != "A" else "B") + cursor[-1]
    for bad in (flipped, cursor[:-1], "x" * 40):
        assert_problem(await req(http, "GET", f"/{pid}/audit?cursor={bad}", owner), 400)
    other_list = (await req(http, "GET", f"/{pid}/members?limit=1", owner)).json()
    assert other_list["items"]


async def test_export_needs_step_up_holds_no_pii_and_is_audited(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    viewer = await join(panel_app, http, clock, superuser_conn, iid, "viewer")
    # Real actions write the log: an invite to an address, a role change.
    sent = await req(http, "POST", f"/{pid}/invites", owner, {"email": f"pii-{uuid.uuid4().hex[:6]}@example.edu.tr", "role": "viewer"})
    assert sent.status_code == 201, sent.text
    assert (await req(http, "POST", f"/{pid}/members/{viewer.public_id}/role", owner, {"role": "editor"})).status_code == 200
    # A row written around the guard (as a legacy or hostile writer would) is still redacted on the way out.
    await append(superuser_conn, iid, "=cmd|calc", target="-2+3", metadata={"note": "ali@example.edu.tr", "ok": "editor"})

    clock.advance(timedelta(minutes=11))
    refused = await req(http, "POST", f"/{pid}/audit/export", owner, {})
    assert_problem(refused, 403)
    assert refused.json()["code"] == "step_up_required"
    assert (await mfa_post(http, "/step-up", owner.access, {"code": code_now(owner.secret, clock)})).status_code == 204

    exported = await req(http, "POST", f"/{pid}/audit/export", owner, {"format": "csv"})
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.headers["content-disposition"].startswith(f'attachment; filename="audit-{pid}-')
    assert exported.headers["cache-control"] == "no-store"
    rows = list(csv.DictReader(io.StringIO(exported.text)))
    assert [r["action"] for r in rows][:1] == ["'=cmd|calc"]  # formula neutralized, newest first
    assert rows[0]["target"] == "'-2+3"
    assert "@" not in exported.text and owner.email not in exported.text and "feedface" not in exported.text
    assert json.loads(rows[0]["metadata"]) == {"note": "[redacted]", "ok": "editor"}
    assert (await req(http, "GET", f"/{pid}/audit/export", owner)).status_code == 405  # never a GET
    assert "audit.exported" not in {r["action"] for r in rows}  # the export's own entry is left out

    filtered = await req(http, "POST", f"/{pid}/audit/export", owner, {"format": "jsonl", "action": "member"})
    assert filtered.headers["x-audit-export-rows"] == "1"
    lines = filtered.text.splitlines()
    entries = [json.loads(line) for line in lines]
    assert [e["action"] for e in entries] == ["member.role_changed"]
    assert set(entries[0]) == {"chain_index", "created_at", "actor_type", "actor_id", "action", "target", "metadata"}
    exports = await superuser_conn.fetch(
        "SELECT metadata FROM audit_log WHERE institution_id = $1 AND action = 'audit.exported' ORDER BY chain_index", iid
    )
    assert [json.loads(r["metadata"]) for r in exports] == [
        {"format": "csv", "filtered": False, "rows": len(rows)},
        {"format": "jsonl", "filtered": True, "rows": 1},
    ]
    assert exported.headers["x-audit-export-rows"] == str(len(rows))


async def test_personal_data_cannot_be_written_to_audit_metadata(app_db, superuser_conn) -> None:
    from app.db import tenant_session
    from app.services.audit.chain import record

    iid, _ = await new_institution(superuser_conn)
    for bad in ({"email": "ali@example.edu.tr"}, {"note": "free text with spaces"}, {"nested": {"a": 1}}, {"bad key": 1}):
        with pytest.raises(ValueError):
            async with tenant_session(app_db, iid) as s:
                await record(s, institution_id=iid, actor_type="system", action="test.metadata", metadata=bad)
    assert await superuser_conn.fetchval("SELECT count(*) FROM audit_log WHERE institution_id = $1", iid) == 0


# --- manage.py audit-verify -----------------------------------------------------------------------------------------


async def run_verify(maint_db, anchors, slug: str | None, *, init: bool = True) -> tuple[int, list[dict]]:
    import contextlib

    import manage

    out = io.StringIO()
    args = argparse.Namespace(anchors=str(anchors), institution=slug, init=init)
    with contextlib.redirect_stdout(out):
        code = await manage._audit_verify(maint_db, args, __import__("datetime").datetime(2026, 12, 8, tzinfo=__import__("datetime").UTC))
    return code, [json.loads(line) for line in out.getvalue().splitlines()]


async def slug_of(superuser_conn, iid: uuid.UUID) -> str:
    return await superuser_conn.fetchval("SELECT slug FROM institutions WHERE id = $1", iid)


async def test_audit_verify_passes_an_intact_chain_and_writes_its_anchor(maint_db, superuser_conn, tmp_path) -> None:
    iid, _ = await new_institution(superuser_conn)
    for _ in range(3):
        await append(superuser_conn, iid, "member.removed")
    anchors = tmp_path / "anchors.jsonl"
    code, report = await run_verify(maint_db, anchors, await slug_of(superuser_conn, iid))
    assert code == 0 and report == [{"institution": await slug_of(superuser_conn, iid), "rows": 3, "broken": [], "truncated": False, "ok": True}]
    anchor = json.loads(anchors.read_text(encoding="utf-8"))
    head = await superuser_conn.fetchrow("SELECT chain_index, row_hash FROM audit_log WHERE institution_id = $1 ORDER BY chain_index DESC LIMIT 1", iid)
    assert anchor["institution_id"] == str(iid) and anchor["chain_index"] == 3 and anchor["row_hash"] == bytes(head["row_hash"]).hex()
    # Still intact as the chain grows past the anchor.
    await append(superuser_conn, iid, "member.removed")
    assert (await run_verify(maint_db, anchors, await slug_of(superuser_conn, iid), init=False))[0] == 0
    assert len(anchors.read_text(encoding="utf-8").splitlines()) == 2


async def test_audit_verify_fails_on_an_edited_row(maint_db, superuser_conn, tmp_path) -> None:
    iid, _ = await new_institution(superuser_conn)
    for _ in range(3):
        await append(superuser_conn, iid, "member.removed")
    anchors = tmp_path / "anchors.jsonl"
    await superuser_conn.execute("UPDATE audit_log SET action = 'member.added' WHERE institution_id = $1 AND chain_index = 2", iid)
    code, report = await run_verify(maint_db, anchors, await slug_of(superuser_conn, iid))
    assert code == 1 and report[0]["broken"] == [2] and report[0]["ok"] is False
    assert not anchors.exists()  # a damaged chain never becomes an anchor


async def test_audit_verify_fails_on_a_chain_cut_back_past_its_anchor(maint_db, superuser_conn, tmp_path) -> None:
    iid, _ = await new_institution(superuser_conn)
    for _ in range(3):
        await append(superuser_conn, iid, "member.removed")
    anchors = tmp_path / "anchors.jsonl"
    slug = await slug_of(superuser_conn, iid)
    assert (await run_verify(maint_db, anchors, slug))[0] == 0
    await superuser_conn.execute("DELETE FROM audit_log WHERE institution_id = $1 AND chain_index = 3", iid)
    code, report = await run_verify(maint_db, anchors, slug, init=False)
    assert code == 1 and report[0]["truncated"] is True and report[0]["broken"] == []


async def test_audit_verify_refuses_a_damaged_anchor_file_or_unknown_institution(maint_db, superuser_conn, tmp_path) -> None:
    anchors = tmp_path / "anchors.jsonl"
    anchors.write_text('{"institution_id": "not-a-uuid"}\n', encoding="utf-8")
    assert (await run_verify(maint_db, anchors, None, init=False))[0] == 2
    assert (await run_verify(maint_db, tmp_path / "fresh.jsonl", "no-such-slug"))[0] == 2


# --- review regressions -------------------------------------------------------------------------------------------


async def test_out_of_range_dates_are_400_not_500(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    for bad in ("since=0001-01-01T00:00:00%2B01:00", "until=9999-12-31T23:59:59-01:00"):
        assert_problem(await req(http, "GET", f"/{pid}/audit?{bad}", owner), 400)
    assert_problem(await req(http, "POST", f"/{pid}/audit/export", owner, {"since": "0001-01-01T00:00:00+01:00"}), 400)


async def test_an_export_over_the_cap_is_refused_not_cut_short(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    import app.services.audit.log as audit_log

    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    for _ in range(4):
        await append(superuser_conn, iid, "member.removed")
    monkeypatch.setattr(audit_log, "EXPORT_MAX_ROWS", 3)
    refused = await req(http, "POST", f"/{pid}/audit/export", owner, {})
    assert_problem(refused, 400)
    assert refused.json()["code"] == "export_too_large"
    assert await superuser_conn.fetchval("SELECT count(*) FROM audit_log WHERE institution_id = $1 AND action = 'audit.exported'", iid) == 0
    narrowed = await req(http, "POST", f"/{pid}/audit/export", owner, {"format": "jsonl", "action": "member.removed", "until": "2000-01-01T00:00:00Z"})
    assert narrowed.status_code == 200 and narrowed.headers["x-audit-export-rows"] == "0" and narrowed.text == ""


async def test_audit_verify_needs_init_for_a_missing_anchor_file(maint_db, superuser_conn, tmp_path) -> None:
    """Regression: a mistyped anchor path silently turned truncation detection off."""
    iid, _ = await new_institution(superuser_conn)
    await append(superuser_conn, iid, "member.removed")
    slug = await slug_of(superuser_conn, iid)
    missing = tmp_path / "typo.jsonl"
    assert (await run_verify(maint_db, missing, slug, init=False))[0] == 2
    assert not missing.exists()
    assert (await run_verify(maint_db, missing, slug, init=True))[0] == 0 and missing.exists()


async def test_audit_verify_file_problems_are_usage_errors_not_tamper_alarms(maint_db, superuser_conn, tmp_path) -> None:
    """Regression: unreadable, non-UTF-8 or unwritable anchor files exited 1 (the tamper code)."""
    iid, _ = await new_institution(superuser_conn)
    await append(superuser_conn, iid, "member.removed")
    slug = await slug_of(superuser_conn, iid)
    binary = tmp_path / "binary.jsonl"
    binary.write_bytes(b"\xff\xfe\x00garbage")
    assert (await run_verify(maint_db, binary, slug, init=False))[0] == 2
    directory = tmp_path / "a-directory"
    directory.mkdir()
    assert (await run_verify(maint_db, directory, slug, init=False))[0] == 2
    assert (await run_verify(maint_db, tmp_path / "no-such-dir" / "anchors.jsonl", slug, init=True))[0] == 2


async def test_audit_verify_appends_cleanly_after_a_hand_edited_last_line(maint_db, superuser_conn, tmp_path) -> None:
    iid, _ = await new_institution(superuser_conn)
    await append(superuser_conn, iid, "member.removed")
    slug = await slug_of(superuser_conn, iid)
    anchors = tmp_path / "anchors.jsonl"
    assert (await run_verify(maint_db, anchors, slug))[0] == 0
    anchors.write_text(anchors.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    await append(superuser_conn, iid, "member.removed")
    assert (await run_verify(maint_db, anchors, slug, init=False))[0] == 0
    assert (await run_verify(maint_db, anchors, slug, init=False))[0] == 0
    assert len(anchors.read_text(encoding="utf-8").splitlines()) == 3


async def test_support_resources_must_be_safe_tokens_before_any_access(panel_app) -> None:
    from app.services.identity.invites import Actor

    staff = Actor(uuid.uuid4(), "usr_" + "s" * 22, "staff")
    with pytest.raises(ValueError, match="short token"):
        async with panel_app.state.support.open_support_session(staff, "inst_" + "A" * 22, "metadata", "sources/src_x", ip_hash=None):
            pass
