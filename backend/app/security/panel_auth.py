"""Panel authentication dependencies, cookies and CSRF (SEC-046, SEC-047).

- `AdminSession`: a live session whose MFA step is done; the default for panel routes.
- `RecentMfaSession`: an `AdminSession` whose last TOTP check is under 10 minutes
  old; required by every sensitive action (SEC-045): `sk_` key creation, role
  change, member removal, domain add, bot deletion, data export, support access
  grant, publish-gate override.
- `PendingMfaSession`: a live session that may not have passed MFA yet; only for
  routes a half-signed-in user needs (logging out; TOTP enrolment in #16).
  Forgetting the MFA check therefore fails closed.
- `RefreshCredential`: the refresh cookie, for the rotation endpoint only.
- `LogoutCredentials`: either cookie, for logout only, so logging out still works
  after the access token expired; the service revokes only the family a cookie proves.

Cookies are `__Host-` prefixed, HttpOnly, Secure, SameSite=Strict, Path=/.
State-changing panel requests must also carry the custom CSRF header and an
Origin equal to the panel origin.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Header, Request, Response

from app.errors import ProblemError
from app.security.route_auth import auth_dependency
from app.services.auth.sessions import IssuedSession, SessionPrincipal, SessionService

ACCESS_COOKIE = "__Host-jb_access"
REFRESH_COOKIE = "__Host-jb_refresh"
CSRF_HEADER = "x-justbot-csrf"
CSRF_HEADER_VALUE = "1"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_COOKIE_ATTRIBUTES = {"path": "/", "secure": True, "httponly": True, "samesite": "strict"}


def session_service(request: Request) -> SessionService:
    return request.app.state.sessions


async def require_csrf(
    request: Request,
    x_justbot_csrf: Annotated[str | None, Header()] = None,
    origin: Annotated[str | None, Header()] = None,
) -> None:
    """Not an auth gate: a second layer under SameSite=Strict for state-changing requests.
    Declared as header parameters so the API schema (and its fuzzer) knows about them."""
    if request.method in SAFE_METHODS:
        return
    if x_justbot_csrf != CSRF_HEADER_VALUE or origin != request.app.state.settings.public_panel_origin:
        raise ProblemError(403, "forbidden")


@auth_dependency
async def pending_mfa_session(request: Request) -> SessionPrincipal:
    principal = await session_service(request).authenticate(request.cookies.get(ACCESS_COOKIE))
    if principal is None:
        raise ProblemError(401, "unauthorized")
    return principal


@auth_dependency
async def admin_session(principal: Annotated[SessionPrincipal, Depends(pending_mfa_session)]) -> SessionPrincipal:
    if principal.mfa_verified_at is None:
        raise ProblemError(403, "forbidden")
    return principal


@auth_dependency
async def recent_mfa_session(
    request: Request, principal: Annotated[SessionPrincipal, Depends(admin_session)]
) -> SessionPrincipal:
    from app.services.auth.mfa import mfa_is_recent

    if not mfa_is_recent(principal, request.app.state.clock()):
        raise ProblemError(403, "step_up_required")
    return principal


@auth_dependency
async def refresh_credential(request: Request) -> str:
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise ProblemError(401, "unauthorized")
    return token


@dataclass(frozen=True)
class SessionCookies:
    access: str | None
    refresh: str | None


@auth_dependency
async def logout_credentials(request: Request) -> SessionCookies:
    access = request.cookies.get(ACCESS_COOKIE) or None
    refresh = request.cookies.get(REFRESH_COOKIE) or None
    if access is None and refresh is None:
        raise ProblemError(401, "unauthorized")
    return SessionCookies(access, refresh)


AdminSession = Annotated[SessionPrincipal, Depends(admin_session)]
PendingMfaSession = Annotated[SessionPrincipal, Depends(pending_mfa_session)]
RecentMfaSession = Annotated[SessionPrincipal, Depends(recent_mfa_session)]
RefreshCredential = Annotated[str, Depends(refresh_credential)]
LogoutCredentials = Annotated[SessionCookies, Depends(logout_credentials)]


def set_session_cookies(response: Response, issued: IssuedSession, now: datetime) -> None:
    access_age = max(0, int((issued.access_expires_at - now).total_seconds()))
    refresh_age = max(0, int((issued.refresh_expires_at - now).total_seconds()))
    response.set_cookie(ACCESS_COOKIE, issued.access_token, max_age=access_age, **_COOKIE_ATTRIBUTES)
    response.set_cookie(REFRESH_COOKIE, issued.refresh_token, max_age=refresh_age, **_COOKIE_ATTRIBUTES)


def clear_session_cookies(response: Response) -> None:
    for name in (ACCESS_COOKIE, REFRESH_COOKIE):
        response.delete_cookie(name, **_COOKIE_ATTRIBUTES)


def client_ip(request: Request) -> str | None:
    """The peer address as the ASGI server reports it (proxy headers are the server's job)."""
    return request.client.host if request.client else None
