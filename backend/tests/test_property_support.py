# covers: SEC-050, SEC-051
"""Property tests for support grant input: an unknown scope, a lifetime outside 1..72 hours, a
malformed address or grant id is a plain 4xx before the database is touched."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.errors import ProblemError
from app.security.cursor import CursorCodec
from app.services.identity.members import TenantPrincipal
from app.services.identity.invites import Actor
from app.services.identity.support import SupportService, support_members

CTX = TenantPrincipal(None, uuid.UUID(int=1), "usr_x", uuid.UUID(int=2), "inst_x", "owner")  # type: ignore[arg-type]


class Untouchable:
    def __getattr__(self, name):
        raise AssertionError("no database, Redis or mail for refused input")


def service() -> SupportService:
    u = Untouchable()
    return SupportService(u, u, u, CursorCodec(bytes(32)), lambda: datetime(2026, 12, 7, tzinfo=UTC))  # type: ignore[arg-type]


@given(scope=st.text(max_size=12), hours=st.integers(min_value=-10**6, max_value=10**6))
@example(scope="metadata", hours=73)
@example(scope="metadata", hours=0)
@example(scope="Content", hours=4)
def test_out_of_range_grants_are_refused_without_io(scope: str, hours: int) -> None:
    if scope in ("metadata", "content") and 1 <= hours <= 72:
        return
    with pytest.raises(ProblemError) as caught:
        asyncio.run(service().grant(CTX, staff_email="a@b.edu.tr", scope=scope, hours=hours, reason="x" * 10, ip_hash=None))
    assert caught.value.status == 400


@given(st.text(max_size=80).filter(lambda s: "@" not in s))
def test_malformed_staff_addresses_are_refused_without_io(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        asyncio.run(service().grant(CTX, staff_email=raw, scope="metadata", hours=4, reason="x" * 10, ip_hash=None))
    assert caught.value.status == 400


@given(st.text(max_size=60).filter(lambda s: not s.startswith("sag_") or len(s) != 26))
@example("sag_")
@example("inv_" + "A" * 22)
def test_malformed_grant_ids_are_404_without_io(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        asyncio.run(service().revoke(CTX, raw, ip_hash=None))
    assert caught.value.status == 404


STAFF = Actor(uuid.UUID(int=5), "usr_y", "staff")


@given(st.text(max_size=60).filter(lambda s: not s.startswith("inst_") or len(s) != 27))
@example("inst_")
@example("sag_" + "A" * 22)
def test_malformed_institution_ids_are_404_for_staff_without_io(raw: str) -> None:
    async def run() -> None:
        async with service().open_support_session(STAFF, raw, "metadata", "members", ip_hash=None):
            raise AssertionError("no session for a malformed id")

    with pytest.raises(ProblemError) as caught:
        asyncio.run(run())
    assert caught.value.status == 404


@given(st.text(max_size=128))
@example("")
def test_forged_cursors_are_400_without_io(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        asyncio.run(service().list_grants(CTX, limit=10, cursor=raw))
    assert caught.value.status == 400
    with pytest.raises(ProblemError) as caught:
        asyncio.run(support_members(service(), STAFF, "inst_" + "A" * 22, limit=10, cursor=raw, ip_hash=None))
    assert caught.value.status == 400
