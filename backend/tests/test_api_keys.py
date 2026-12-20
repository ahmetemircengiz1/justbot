# covers: SEC-090, SEC-091, SEC-093, SEC-062, SEC-002, API-021
"""Secret institution keys: the panel endpoints and the bearer authentication (#149)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends

from app.security.api_key_auth import require_key
from app.services.api_keys.keys import well_formed
from app.services.api_keys.service import KeyPrincipal
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)
from tests.test_widgets import bot

pytestmark = [pytest.mark.db, pytest.mark.redis]

probe = APIRouter()


@probe.get("/v1/probe/{bot_id}")
async def probe_bot(bot_id: str, request_key: Annotated[KeyPrincipal, Depends(require_key("chat"))]) -> dict[str, str]:
    return {"key": request_key.key_public_id, "bot": bot_id}


@pytest.fixture
def api(panel_app):
    panel_app.include_router(probe)
    return panel_app


async def owner_of(api, http, clock, conn):
    iid, pid = await new_institution(conn)
    return iid, pid, await join(api, http, clock, conn, iid, "owner")


async def create(http, pid, who, **body):
    return await req(http, "POST", f"/{pid}/api-keys", who, {"name": "SIS", "scopes": ["chat"], **body})


async def call(http, key: str | None):
    return await http.get("/v1/probe/x", headers={"Authorization": f"Bearer {key}"} if key is not None else {})


async def test_only_an_owner_manages_keys(api, http, clock, superuser_conn) -> None:
    iid, pid, owner = await owner_of(api, http, clock, superuser_conn)
    key = (await create(http, pid, owner)).json()["api_key"]["id"]
    for role in ("editor", "viewer"):
        other = await join(api, http, clock, superuser_conn, iid, role)
        assert_problem(await req(http, "GET", f"/{pid}/api-keys", other), 403)
        assert_problem(await create(http, pid, other), 403)
        assert_problem(await req(http, "POST", f"/{pid}/api-keys/{key}/rotate", other, {}), 403)
        assert_problem(await req(http, "POST", f"/{pid}/api-keys/{key}/revoke", other), 403)


async def test_making_a_key_needs_a_fresh_totp_and_revoking_does_not(api, http, clock, superuser_conn) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    created = (await create(http, pid, owner)).json()
    clock.advance(timedelta(minutes=11))
    assert_problem(await create(http, pid, owner), 403)
    assert_problem(await req(http, "POST", f"/{pid}/api-keys/{created['api_key']['id']}/rotate", owner, {}), 403)
    assert (await req(http, "POST", f"/{pid}/api-keys/{created['api_key']['id']}/revoke", owner)).status_code == 204
    assert_problem(await call(http, created["key"]), 401)


async def test_the_key_is_shown_once_and_never_stored_or_audited(api, http, clock, superuser_conn) -> None:
    iid, pid, owner = await owner_of(api, http, clock, superuser_conn)
    response = await create(http, pid, owner)
    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    created = response.json()
    key = created["key"]
    assert well_formed(key) and key.startswith("sk_test_") and created["api_key"]["key_prefix"] == key[:12]
    listed = await req(http, "GET", f"/{pid}/api-keys", owner)
    assert key not in listed.text and [k["id"] for k in listed.json()["items"]] == [created["api_key"]["id"]]
    row = await superuser_conn.fetchrow("SELECT * FROM api_keys WHERE institution_id = $1", iid)
    assert len(row["key_hash"]) == 32 and key not in repr(dict(row))
    audit = await superuser_conn.fetch("SELECT action, metadata FROM audit_log WHERE institution_id = $1", iid)
    assert "api_key.created" in [r["action"] for r in audit]
    assert key not in json.dumps([dict(r) for r in audit])


async def test_a_key_works_until_it_is_revoked_or_expires(api, http, clock, superuser_conn) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    first = (await create(http, pid, owner)).json()
    second = (await create(http, pid, owner, expires_in_days=1)).json()
    ok = await call(http, first["key"])
    assert ok.status_code == 200 and ok.json()["key"] == first["api_key"]["id"]
    assert (await req(http, "POST", f"/{pid}/api-keys/{first['api_key']['id']}/revoke", owner)).status_code == 204
    assert (await req(http, "POST", f"/{pid}/api-keys/{first['api_key']['id']}/revoke", owner)).status_code == 204
    assert_problem(await call(http, first["key"]), 401)  # the very next request
    assert (await call(http, second["key"])).status_code == 200
    clock.advance(timedelta(days=1))
    assert_problem(await call(http, second["key"]), 401)


async def test_a_rotated_key_overlaps_for_a_limited_time(api, http, clock, superuser_conn) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    old = (await create(http, pid, owner)).json()
    path = f"/{pid}/api-keys/{old['api_key']['id']}"
    new = (await req(http, "POST", f"{path}/rotate", owner, {"overlap_hours": 2})).json()
    assert new["key"] != old["key"] and new["api_key"]["id"] == old["api_key"]["id"]
    assert new["api_key"]["previous_valid_until"] is not None
    assert (await call(http, old["key"])).status_code == (await call(http, new["key"])).status_code == 200
    newest = (await req(http, "POST", f"{path}/rotate", owner, {"overlap_hours": 2})).json()
    assert_problem(await call(http, old["key"]), 401)  # only the last replaced one overlaps
    clock.advance(timedelta(hours=2))
    assert_problem(await call(http, new["key"]), 401)
    assert (await call(http, newest["key"])).status_code == 200


async def test_a_rotation_without_overlap_stops_the_old_key_at_once(api, http, clock, superuser_conn) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    old = (await create(http, pid, owner)).json()
    path = f"/{pid}/api-keys/{old['api_key']['id']}"
    assert_problem(await req(http, "POST", f"{path}/rotate", owner, {"overlap_hours": 25}), 422)
    new = (await req(http, "POST", f"{path}/rotate", owner, {"overlap_hours": 0})).json()
    assert_problem(await call(http, old["key"]), 401)
    await req(http, "POST", f"{path}/revoke", owner)
    assert_problem(await call(http, new["key"]), 401)
    assert_problem(await req(http, "POST", f"{path}/rotate", owner, {}), 409)


async def test_the_address_list_is_enforced_without_saying_so(api, http, clock, superuser_conn) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    away = (await create(http, pid, owner, ip_allowlist=["203.0.113.0/24"])).json()
    home = (await create(http, pid, owner, ip_allowlist=["198.51.100.0/24", "::1"])).json()
    refused = await call(http, away["key"])
    unknown = await call(http, "sk_test_" + "A" * 36)
    assert_problem(refused, 401)
    assert refused.json()["title"] == unknown.json()["title"] and refused.json()["code"] == unknown.json()["code"]
    assert (await call(http, home["key"])).status_code == 200
    assert home["api_key"]["ip_allowlist"] == ["198.51.100.0/24", "::1/128"]


@pytest.mark.parametrize("body", [
    {"ip_allowlist": ["0.0.0.0/0"]}, {"ip_allowlist": ["::/0"]}, {"ip_allowlist": ["10.0.0.5/24"]}, {"ip_allowlist": ["ytu.edu.tr"]},
    {"ip_allowlist": ["::ffff:10.0.0.1"]}, {"bot_ids": ["bot_x"]}, {"rate_limit_per_min": 100_000}, {"name": "   "},
])
async def test_unusable_fields_are_refused(api, http, clock, superuser_conn, body) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    assert_problem(await create(http, pid, owner, **body), 400)


async def test_a_scope_is_needed_and_a_bad_header_is_401(api, http, clock, superuser_conn) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    pusher = (await create(http, pid, owner, scopes=["sources:write"])).json()
    assert_problem(await call(http, pusher["key"]), 403)
    for key in (None, "", "x", pusher["key"][:-1], pusher["key"] + "A", "sk_live_" + pusher["key"][8:]):
        assert_problem(await call(http, key), 401)
    assert (await call(http, None)).headers["www-authenticate"] == "Bearer"


async def test_a_key_is_rate_limited_by_its_own_setting(api, http, clock, superuser_conn) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    slow = (await create(http, pid, owner, rate_limit_per_min=2)).json()
    other = (await create(http, pid, owner)).json()
    assert [(await call(http, slow["key"])).status_code for _ in range(3)] == [200, 200, 429]
    assert (await call(http, other["key"])).status_code == 200


async def test_a_key_is_kept_to_its_institution_and_its_bots(api, http, clock, superuser_conn) -> None:
    _, pid, owner = await owner_of(api, http, clock, superuser_conn)
    iid2, pid2, owner2 = await owner_of(api, http, clock, superuser_conn)
    mine = await bot(http, pid, owner, "Bir", published=False, superuser_conn=superuser_conn)
    second = await bot(http, pid, owner, "İki", published=False, superuser_conn=superuser_conn)
    foreign = await bot(http, pid2, owner2, "Yabancı", published=False, superuser_conn=superuser_conn)
    assert_problem(await create(http, pid, owner, bot_ids=[foreign]), 404)
    created = (await create(http, pid, owner, bot_ids=[mine])).json()
    assert created["api_key"]["bot_ids"] == [mine] and created["api_key"]["all_bots"] is False
    keys = api.state.api_keys
    principal = await keys.authenticate(created["key"], "127.0.0.1")
    assert await keys.bot(principal, mine)
    from app.errors import ProblemError

    for hidden in (second, foreign, "bot_x"):
        with pytest.raises(ProblemError) as refused:
            await keys.bot(principal, hidden)
        assert refused.value.status == 404
    # The list is kept when its only bot is deleted: the key never widens to every bot.
    await superuser_conn.execute("DELETE FROM bots WHERE public_id = $1", mine)
    principal = await keys.authenticate(created["key"], "127.0.0.1")
    with pytest.raises(ProblemError):
        await keys.bot(principal, second)
    listed = (await req(http, "GET", f"/{pid}/api-keys", owner)).json()["items"][0]
    assert listed["bot_ids"] == [] and listed["all_bots"] is False
    assert_problem(await req(http, "POST", f"/{pid2}/api-keys/{created['api_key']['id']}/revoke", owner2), 404)
    await superuser_conn.execute("UPDATE institutions SET status = 'suspended' WHERE public_id = $1", pid)
    assert await keys.authenticate(created["key"], "127.0.0.1") is None


async def test_the_last_use_is_written_at_most_once_a_minute(api, http, clock, superuser_conn) -> None:
    iid, pid, owner = await owner_of(api, http, clock, superuser_conn)
    created = (await create(http, pid, owner)).json()

    async def last():
        return await superuser_conn.fetchval("SELECT last_used_at FROM api_keys WHERE institution_id = $1", iid)

    assert await last() is None
    await call(http, created["key"])
    first = await last()
    clock.advance(timedelta(seconds=30))
    await call(http, created["key"])
    assert await last() == first
    clock.advance(timedelta(seconds=31))
    await call(http, created["key"])
    assert await last() > first
