# covers: SEC-063, SEC-049, OPS-073
"""A platform admin sets an institution's monthly token budget (the cost runbook's lever); the
change is audited with both figures, support staff cannot make it, and an unknown institution
is 404."""

from __future__ import annotations

import pytest

from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    assert_problem,
    clock,
    http,
    panel_app,
)
from tests.test_platform_invites import active_institution, call, domain, gate_open, make_staff  # noqa: F401

pytestmark = [pytest.mark.db, pytest.mark.redis]


async def test_an_admin_sets_the_budget_and_it_is_audited(panel_app, http, clock, superuser_conn, gate_open) -> None:
    staff = await make_staff(panel_app, http, clock, superuser_conn)
    iid = await active_institution(http, staff, [domain()])
    set_ = await call(http, "PUT", f"/institutions/{iid}/budget", staff.access, {"monthly_token_budget": 5_000_000})
    assert set_.status_code == 200, set_.text
    assert set_.json() == {"monthly_token_budget": 5_000_000}
    # The same figure again is no change.
    assert (await call(http, "PUT", f"/institutions/{iid}/budget", staff.access, {"monthly_token_budget": 5_000_000})).status_code == 200
    row = await superuser_conn.fetchrow("SELECT id, monthly_token_budget FROM institutions WHERE public_id = $1", iid)
    assert row["monthly_token_budget"] == 5_000_000
    audits = await superuser_conn.fetch(
        "SELECT metadata FROM audit_log WHERE institution_id = $1 AND action = 'institution.budget_changed'", row["id"]
    )
    assert len(audits) == 1
    assert '"after": 5000000' in audits[0]["metadata"] and '"before": 0' in audits[0]["metadata"]


async def test_support_cannot_set_it_and_bad_figures_are_refused(panel_app, http, clock, superuser_conn, gate_open) -> None:
    admin = await make_staff(panel_app, http, clock, superuser_conn)
    iid = await active_institution(http, admin, [domain()])
    support = await make_staff(panel_app, http, clock, superuser_conn, role="support")
    assert_problem(await call(http, "PUT", f"/institutions/{iid}/budget", support.access, {"monthly_token_budget": 1}), 403)
    assert (await call(http, "PUT", f"/institutions/{iid}/budget", admin.access, {"monthly_token_budget": -1})).status_code == 422
    assert (await call(http, "PUT", f"/institutions/{iid}/budget", admin.access, {"monthly_token_budget": 1, "x": 1})).status_code == 422
    assert_problem(
        await call(http, "PUT", "/institutions/inst_" + "Z" * 22 + "/budget", admin.access, {"monthly_token_budget": 1}), 404
    )
