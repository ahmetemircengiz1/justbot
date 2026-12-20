"""Institution API authentication: `Authorization: Bearer sk_...` (Spec 05 section 1, SEC-091).

`require_key(scope)` reads the key's row on every request. A missing, unknown, revoked or expired
key, or one used from an address outside its list, is one 401; a key without the scope is a 403.
A request that passes is counted against its key, institution and address (SEC-062). Failed
attempts are counted per address, apart from the good ones, so guessing is slowed down without
locking out the institution's own servers behind the same address.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Header, Request

from app.errors import ProblemError
from app.models.api_key import API_KEY_SCOPES
from app.security.panel_auth import client_ip
from app.security.route_auth import auth_dependency
from app.services.api_keys.keys import KEY_LENGTH
from app.services.api_keys.service import KeyPrincipal
from app.services.limits.tiers import RequestScope, check_rate


def bearer_key(authorization: str | None) -> str | None:
    if authorization is None or not authorization.startswith("Bearer sk_"):
        return None
    key = authorization[len("Bearer ") :]
    return key if len(key) == KEY_LENGTH and key.isascii() else None


def require_key(*scopes: str, counted: bool = True) -> Callable[..., Coroutine[Any, Any, KeyPrincipal]]:
    """`scopes`: the key needs one of them. `counted=False`: the endpoint counts the request
    itself, with the bot it reaches."""
    if not scopes or any(scope not in API_KEY_SCOPES for scope in scopes):
        raise ValueError("require_key needs one or more key scopes")
    needed = frozenset(scopes)

    @auth_dependency
    async def dependency(
        request: Request, authorization: Annotated[str | None, Header(max_length=256)] = None
    ) -> KeyPrincipal:
        state, ip = request.app.state, client_ip(request) or ""
        key = bearer_key(authorization)
        principal = await state.api_keys.authenticate(key, ip) if key is not None else None
        if principal is None:
            await check_rate(state.tiered_limiter, RequestScope(ip=ip, ip_bucket="api-refused:"), state.chat_rates)
            raise ProblemError(401, "unauthorized", {"WWW-Authenticate": "Bearer"})
        if not needed & principal.scopes:
            raise ProblemError(403, "forbidden")
        if counted:
            rates = dataclasses.replace(state.chat_rates, api_key_per_minute=principal.rate_per_minute)
            await check_rate(state.tiered_limiter, key_scope(principal, ip), rates)
        return principal

    dependency.__name__ = "require_key_" + "_".join(sorted(s.replace(":", "_") for s in needed))
    return dependency


def key_scope(principal: KeyPrincipal, ip: str, *, bot_id: str | None = None) -> RequestScope:
    key = str(principal.key_id)
    return RequestScope(
        ip=ip,
        institution_id=str(principal.institution_id),
        bot_id=bot_id,
        api_key_id=key,
        ip_bucket=f"api:{key}:",  # one server per key: its address is not shared with the visitors'
    )


AnyKey = Annotated[KeyPrincipal, Depends(require_key(*API_KEY_SCOPES))]
SourcesKey = Annotated[KeyPrincipal, Depends(require_key("sources:write"))]
ChatKey = Annotated[KeyPrincipal, Depends(require_key("chat", counted=False))]
