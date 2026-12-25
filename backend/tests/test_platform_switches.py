# covers: OPS-073, SEC-040, SEC-045, SEC-050
"""The platform-wide search-only switch: only admin staff with a fresh TOTP check turn it, it is
audited in the platform tenant's chain, every tenant session reads it and none may change it."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import text

from app.db import tenant_session
from app.ids import PLATFORM_INSTITUTION_ID
from tests.test_panel_mfa import code_now, post as mfa_post
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)
from tests.test_platform_invites import call, gate_open, make_staff  # noqa: F401  (fixture)

pytestmark = [pytest.mark.db, pytest.mark.redis]

PATH = "/switches/search-only"


@pytest.fixture
async def switch_off(superuser_conn):
    yield
    await superuser_conn.execute("UPDATE platform_switches SET enabled = false, reason = '' WHERE name = 'search_only'")


async def test_admin_turns_search_only_on_and_off_and_it_is_audited(
    panel_app, http, clock, superuser_conn, gate_open, switch_off
) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    first = await call(http, "GET", PATH, staff.access)
    assert first.status_code == 200 and first.json()["enabled"] is False
    on = await call(http, "PUT", PATH, staff.access, {"enabled": True, "reason": "provider incident"})
    assert on.status_code == 200 and on.json()["enabled"] is True and on.json()["reason"] == "provider incident"
    assert await panel_app.state.switches.search_only() is True
    # The same value and reason again writes nothing; a new reason is its own entry.
    assert (await call(http, "PUT", PATH, staff.access, {"enabled": True, "reason": "provider incident"})).status_code == 200
    assert (await call(http, "PUT", PATH, staff.access, {"enabled": True, "reason": "still"})).status_code == 200
    assert (await call(http, "PUT", PATH, staff.access, {"enabled": False})).status_code == 200
    assert await panel_app.state.switches.search_only() is False
    actions = await superuser_conn.fetch(
        "SELECT action, target, actor_type FROM audit_log WHERE institution_id = $1 AND action LIKE 'platform.search_only%' ORDER BY chain_index",
        PLATFORM_INSTITUTION_ID,
    )
    assert [(r["action"], r["target"], r["actor_type"]) for r in actions] == [
        ("platform.search_only_on", "search_only", "staff"),
        ("platform.search_only_reason", "search_only", "staff"),
        ("platform.search_only_off", "search_only", "staff"),
    ]


async def test_support_staff_reads_but_cannot_turn_it(panel_app, http, clock, superuser_conn, gate_open, switch_off) -> None:
    support = await make_staff(panel_app, http, clock, superuser_conn, role="support")
    assert (await call(http, "GET", PATH, support.access)).status_code == 200
    assert_problem(await call(http, "PUT", PATH, support.access, {"enabled": True}), 403)
    assert await superuser_conn.fetchval("SELECT enabled FROM platform_switches WHERE name = 'search_only'") is False


async def test_turning_it_needs_a_recent_totp_and_strangers_see_nothing(
    panel_app, http, clock, superuser_conn, gate_open, switch_off
) -> None:
    assert_problem(await call(http, "GET", PATH, None), 404)
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    clock.advance(timedelta(minutes=11))
    stale = await call(http, "PUT", PATH, staff.access, {"enabled": True})
    assert_problem(stale, 403)
    assert stale.json()["code"] == "step_up_required"
    assert (await mfa_post(http, "/step-up", staff.access, {"code": code_now(staff.secret, clock)})).status_code == 204
    assert (await call(http, "PUT", PATH, staff.access, {"enabled": True})).status_code == 200
    bad = await call(http, "PUT", PATH, staff.access, {"enabled": True, "reason": "x\u0000y"})
    assert bad.status_code in (400, 422)


async def test_a_tenant_session_reads_the_switch_but_cannot_change_it(panel_app, switch_off) -> None:
    async with tenant_session(panel_app.state.db, PLATFORM_INSTITUTION_ID) as s:
        assert (await s.execute(text("SELECT enabled FROM platform_switches WHERE name = 'search_only'"))).scalar_one() is False
        changed = await s.execute(text("UPDATE platform_switches SET enabled = true WHERE name = 'search_only'"))
        assert changed.rowcount == 0  # the staff policy alone lets an update through


async def test_the_worker_llm_refuses_while_search_only_before_any_call() -> None:
    from app.providers.base import ProviderError, ProviderErrorKind
    from app.providers.fakes import FakeLLM
    from app.providers.llm import LLMMessage, LLMRequest
    from app.services.platform.switches import SwitchedLLM

    state = {"on": True}

    async def search_only() -> bool:
        return state["on"]

    inner = FakeLLM()
    llm = SwitchedLLM(inner, search_only)
    request = LLMRequest(system="s", messages=(LLMMessage(role="user", text="q"),))
    with pytest.raises(ProviderError) as refused:
        await llm.generate(request)
    assert refused.value.kind is ProviderErrorKind.UNAVAILABLE and inner.calls == []
    state["on"] = False
    assert (await llm.generate(request)).text
    assert len(inner.calls) == 1


async def test_a_refused_call_reserves_and_bills_no_budget() -> None:
    """The worker wraps the meter, never the other way round: the switch refuses first."""
    import inspect

    from app.providers.base import ProviderError
    from app.providers.fakes import FakeLLM
    from app.providers.llm import LLMMessage, LLMRequest
    from app.services.limits.quota import MeteredLLM
    from app.services.platform.switches import SwitchedLLM
    from app.workers import tasks

    booked: list[str] = []

    class Meter:
        async def reserve(self, name, estimate):  # noqa: ANN001, ANN202
            booked.append("reserve")
            return None, None

        async def settle(self, scope, reservation, tokens):  # noqa: ANN001, ANN202
            booked.append("settle")

    async def on() -> bool:
        return True

    llm = SwitchedLLM(MeteredLLM(FakeLLM(), Meter()), on)  # type: ignore[arg-type]
    with pytest.raises(ProviderError):
        await llm.generate(LLMRequest(system="s", messages=(LLMMessage(role="user", text="q"),)))
    assert booked == []
    assert "SwitchedLLM(MeteredLLM(limited, meter)" in inspect.getsource(tasks.gate_handlers)  # the rate limit sits inside the meter
