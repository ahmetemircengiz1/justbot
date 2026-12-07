"""Default-deny route gate (SEC-001).

Every route must either depend (directly or transitively) on a function marked
with `@auth_dependency`, or carry a `# PUBLIC ENDPOINT: <reason>` comment in
its handler. `route_auth_violations()` walks the app's route table; the test
suite locks it and `create_app()` refuses to start outside local/test when
it finds a violation. Routes hidden from the OpenAPI schema are violations
too unless allowlisted, because the property API test only reaches what the
schema lists (CON-031).
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

F = TypeVar("F", bound=Callable[..., Any])

AUTH_MARKER = "__justbot_auth__"
PUBLIC_MARKER = re.compile(r"#\s*PUBLIC ENDPOINT:\s*(\S.{9,})")  # a reason of at least 10 characters
HIDDEN_ROUTE_ALLOWLIST: frozenset[str] = frozenset()


def auth_dependency(func: F) -> F:
    """Mark a FastAPI dependency as an authentication/authorization gate."""
    setattr(func, AUTH_MARKER, True)
    return func


DOCS_PATHS: frozenset[str] = frozenset({"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"})


@dataclass(frozen=True)
class RouteEntry:
    """One effective route: prefix, include-level dependencies and schema flag already applied."""

    path: str
    methods: frozenset[str]
    endpoint: Callable[..., Any] | None
    dependant: Dependant | None
    include_in_schema: bool
    is_api_route: bool


def iter_routes(routes: Sequence[Any]) -> Iterator[RouteEntry]:
    """Flatten the route table, descending into included routers.

    FastAPI keeps routes of `include_router` behind a wrapper whose effective
    contexts carry the prefixed path and the merged dependencies; walking only
    `app.routes` would miss them, and reading the original APIRoute would miss
    dependencies added at include time.
    """
    for route in routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if callable(contexts):
            for ctx in contexts():
                yield _entry(ctx, is_api=isinstance(ctx.original_route, APIRoute))
        elif isinstance(route, APIRoute):
            yield _entry(route, is_api=True)
        else:
            yield RouteEntry(
                path=str(getattr(route, "path", repr(route))),
                methods=frozenset(getattr(route, "methods", None) or ()),
                endpoint=getattr(route, "endpoint", None),
                dependant=None,
                include_in_schema=bool(getattr(route, "include_in_schema", False)),
                is_api_route=False,
            )


def _entry(route: Any, *, is_api: bool) -> RouteEntry:
    return RouteEntry(
        path=route.path,
        methods=frozenset(route.methods or ()),
        endpoint=route.endpoint,
        dependant=route.dependant,
        include_in_schema=bool(route.include_in_schema),
        is_api_route=is_api,
    )


def _dependency_calls(dependant: Dependant) -> Iterator[Any]:
    for sub in dependant.dependencies:
        if sub.call is not None:
            yield sub.call
        yield from _dependency_calls(sub)


def has_auth_dependency(entry: RouteEntry) -> bool:
    if entry.dependant is None:
        return False
    return any(getattr(call, AUTH_MARKER, False) for call in _dependency_calls(entry.dependant))


def public_reason(entry: RouteEntry) -> str | None:
    if entry.endpoint is None:
        return None
    try:
        source = inspect.getsource(entry.endpoint)
    except (OSError, TypeError):
        return None
    match = PUBLIC_MARKER.search(source)
    return match.group(1).strip() if match else None


def route_auth_violations(app: FastAPI) -> list[str]:
    docs_enabled = app.openapi_url is not None
    problems: list[str] = []
    for entry in iter_routes(app.routes):
        label = f"{','.join(sorted(entry.methods)) or 'ANY'} {entry.path}"
        if not entry.is_api_route:
            if docs_enabled and entry.path in DOCS_PATHS:
                continue
            problems.append(f"{label}: not a FastAPI APIRoute (mounts and raw routes bypass the gate)")
            continue
        if not entry.include_in_schema and entry.path not in HIDDEN_ROUTE_ALLOWLIST:
            problems.append(f"{label}: hidden from the OpenAPI schema (property API test cannot reach it)")
        if not has_auth_dependency(entry) and public_reason(entry) is None:
            problems.append(f"{label}: no auth dependency and no '# PUBLIC ENDPOINT: <reason>' marker")
    return problems
