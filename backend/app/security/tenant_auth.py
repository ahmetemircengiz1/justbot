"""Tenant-scoped panel authorization: `require_role(...)` (SEC-002, SEC-045, SEC-049).

Routes under `/admin/api/institutions/{institution_id}/…` declare the roles
they allow. The dependency needs a session that passed MFA, reads the
caller's membership of the institution in the path from the database on
every request, and answers:
- 404 when the caller is not a member (or the id is malformed or foreign),
- 403 when the institution is not active or the role is not allowed,
- 403 `step_up_required` when `recent_mfa` is set and the last TOTP check is
  10 minutes old or more.

Role matrix (SEC-049 table, decision record 2026-12-07-roller-ve-aktif-kurum):
members, invites, role changes and removal are owner-only; role changes,
removal and owner invites also need a recent TOTP check. Bots (Spec 04 §7.4):
every member reads them, owners and editors create and edit them, deleting
one is owner-only with a recent TOTP check.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Path, Request

from app.errors import ProblemError
from app.models.identity import MEMBER_ROLES
from app.security.panel_auth import AdminSession
from app.security.route_auth import auth_dependency
from app.services.auth.mfa import mfa_is_recent
from app.services.identity.members import TenantPrincipal

OWNER = ("owner",)
EDITOR_UP = ("owner", "editor")
ANY_MEMBER = ("owner", "editor", "viewer")


def require_role(
    *roles: str, recent_mfa: bool = False, allow_ended: bool = False
) -> Callable[..., Coroutine[Any, Any, TenantPrincipal]]:
    if not roles or any(role not in MEMBER_ROLES for role in roles):
        raise ValueError("require_role needs one or more member roles")
    allowed = frozenset(roles)

    @auth_dependency
    async def dependency(
        request: Request,
        principal: AdminSession,
        institution_id: Annotated[str, Path(min_length=1, max_length=40)],
    ) -> TenantPrincipal:
        if allow_ended:
            ctx = await request.app.state.members.resolve(principal, institution_id, allow_ended=True)
        else:
            ctx = await request.app.state.members.resolve(principal, institution_id)
        if ctx.role not in allowed:
            raise ProblemError(403, "forbidden")
        if recent_mfa and not mfa_is_recent(principal, request.app.state.clock()):
            raise ProblemError(403, "step_up_required")
        return ctx

    dependency.__name__ = (
        f"require_role_{'_'.join(sorted(allowed))}{'_recent_mfa' if recent_mfa else ''}{'_or_ended' if allow_ended else ''}"
    )
    return dependency


Owner = Annotated[TenantPrincipal, Depends(require_role(*OWNER))]
Editor = Annotated[TenantPrincipal, Depends(require_role(*EDITOR_UP))]
OwnerRecentMfa = Annotated[TenantPrincipal, Depends(require_role(*OWNER, recent_mfa=True))]
EditorRecentMfa = Annotated[TenantPrincipal, Depends(require_role(*EDITOR_UP, recent_mfa=True))]
AnyMember = Annotated[TenantPrincipal, Depends(require_role(*ANY_MEMBER))]
# SEC-135: an owner's export, also while the institution's contract has ended (until deletion).
OwnerExport = Annotated[TenantPrincipal, Depends(require_role(*OWNER, recent_mfa=True, allow_ended=True))]
