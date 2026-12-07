# covers: SEC-002, SEC-049
"""Property tests for tenant resolution input: any id that is not a well-formed public id is a
plain 404 before the database is touched; the role factory refuses unknown roles."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.errors import ProblemError
from app.security.cursor import CursorCodec
from app.services.auth.sessions import SessionPrincipal
from app.services.identity.members import MemberService
from app.security.tenant_auth import require_role

PRINCIPAL = SessionPrincipal(uuid.UUID(int=1), uuid.UUID(int=2), "ses_x", uuid.UUID(int=3), datetime(2026, 12, 7, tzinfo=UTC))


class NoDatabase:
    def __getattr__(self, name):
        raise AssertionError("the database must not be reached for a malformed id")


@given(st.text(max_size=60).filter(lambda s: not s.startswith("inst_") or len(s) != 27))
@example("inst_")
@example("inst_" + "!" * 22)
@example("usr_" + "A" * 22)
def test_malformed_institution_ids_are_404_without_a_query(raw: str) -> None:
    service = MemberService(NoDatabase(), CursorCodec(bytes(32)), lambda: datetime(2026, 12, 7, tzinfo=UTC))  # type: ignore[arg-type]
    with pytest.raises(ProblemError) as caught:
        asyncio.run(service.resolve(PRINCIPAL, raw))
    assert caught.value.status == 404


@given(st.lists(st.text(max_size=12), min_size=0, max_size=4))
def test_require_role_accepts_only_member_roles(roles: list[str]) -> None:
    valid = bool(roles) and all(r in ("owner", "editor", "viewer") for r in roles)
    if valid:
        assert callable(require_role(*roles))
    else:
        with pytest.raises(ValueError):
            require_role(*roles)
