"""Platform staff gate for `/platform/api` (Spec 05 section 1, SEC-040, SEC-050).

Order: network allowlist, then a panel session that passed MFA, then a
`platform_staff` row read from the database. Every failure on the way
answers 404, so from outside the gate the API does not exist.

- `PlatformStaff`: any staff role (read-only work).
- `PlatformAdmin`: `admin` role and a TOTP check under 10 minutes old
  (SEC-045); a staff member who is not admin gets 403, a stale check gets
  403 `step_up_required` (the caller already knows the gate exists).
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select

from app.db import user_session
from app.errors import ProblemError
from app.models import PlatformStaff as StaffRow
from app.models import User
from app.security.panel_auth import ACCESS_COOKIE, client_ip, session_service
from app.security.route_auth import auth_dependency
from app.services.auth.mfa import mfa_is_recent
from app.services.auth.sessions import SessionPrincipal
from app.services.identity.invites import Actor


@dataclass(frozen=True)
class StaffPrincipal:
    actor: Actor  # audit identity and the user scope for queries
    role: str
    session: SessionPrincipal


def _hidden() -> ProblemError:
    return ProblemError(404, "not_found")


def parse_networks(cidrs: list[str]) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    return tuple(ipaddress.ip_network(c, strict=True) for c in cidrs)


def network_allowed(ip: str | None, networks) -> bool:
    if not ip or not networks:
        return False
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address in network for network in networks)


async def require_platform_network(request: Request) -> None:
    """Router-level, ahead of CSRF: outside the allowlist even a CSRF failure is a 404."""
    if not network_allowed(client_ip(request), request.app.state.platform_networks):
        raise _hidden()


@auth_dependency
async def platform_staff(request: Request) -> StaffPrincipal:
    await require_platform_network(request)
    principal = await session_service(request).authenticate(request.cookies.get(ACCESS_COOKIE))
    if principal is None or principal.mfa_verified_at is None:
        raise _hidden()
    async with user_session(request.app.state.db, principal.user_id) as s:
        row = (
            await s.execute(
                select(StaffRow.role, User.public_id)
                .join(User, User.id == StaffRow.user_id)
                .where(StaffRow.user_id == principal.user_id)
            )
        ).first()
    if row is None:
        raise _hidden()
    return StaffPrincipal(Actor(principal.user_id, row.public_id, "staff"), row.role, principal)


@auth_dependency
async def platform_admin(
    request: Request, staff: Annotated[StaffPrincipal, Depends(platform_staff)]
) -> StaffPrincipal:
    if staff.role != "admin":
        raise ProblemError(403, "forbidden")
    if not mfa_is_recent(staff.session, request.app.state.clock()):
        raise ProblemError(403, "step_up_required")
    return staff


PlatformStaff = Annotated[StaffPrincipal, Depends(platform_staff)]
PlatformAdmin = Annotated[StaffPrincipal, Depends(platform_admin)]
