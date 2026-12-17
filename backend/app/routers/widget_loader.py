"""widget.js, the embed loader (Spec 05 section 5.1, API-030, SEC-103, #98), and its button theme.

Both live on the chat origin. widget.js is the committed build of `widget/src/loader`
(app/static/loader/<version>/, rebuilt and compared in CI) at a versioned path; a released
version is pinned in widget/loader-release.json and can never change; the institution's snippet pins
it with SRI, so the file is fetched in CORS mode and is answered with `Access-Control-Allow-Origin: *`
(a public, credential-free file). The manifest's sha384 is checked against the file on first use:
a server never hands out a file other than the one the published `integrity` names.

The theme answer tells widget.js the button's color and side. It is given only to a page whose
`Origin` is one of the widget's allowed sites (any other gets the generic 404, and no button is
drawn there); it holds nothing that the hosted page does not show anyway.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import timedelta
from functools import lru_cache
from pathlib import Path as FilePath
from typing import Annotated

from fastapi import APIRouter, Path, Request
from fastapi.responses import JSONResponse, Response

from app.errors import ProblemError
from app.routers.hosted_page import require_chat_origin
from app.security.panel_auth import client_ip
from app.services.widgets.fields import ON_PRIMARY

router = APIRouter(prefix="/widget", tags=["widget-loader"])

STATIC = FilePath(__file__).resolve().parent.parent / "static" / "loader"
_INTEGRITY = re.compile(r"^sha384-[A-Za-z0-9+/]{64}$")
_VERSION = re.compile(r"^v[1-9][0-9]{0,2}$")
_SITE = re.compile(r"^https?://[A-Za-z0-9.-]{1,253}(:\d{1,5})?$")
THEME_WINDOW = timedelta(minutes=1)
LOADER_MAX_AGE = 3600
THEME_MAX_AGE = 300
PROBLEM = {"description": "Problem details (RFC 9457)"}


def unreleased_versions() -> list[str]:
    """Versions served but not pinned in widget/loader-release.json (manifest `released`)."""
    data = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    loader_files()  # the manifest is well formed and every file matches it
    return sorted(version for version, entry in data.items() if entry["released"] is not True)


def require_released_loader() -> None:
    """Production only: every served widget.js version must be pinned. An institution's snippet
    carries its integrity for good, so a file that can still change must never go live."""
    pending = unreleased_versions()
    if pending:
        raise RuntimeError("widget loader versions not released (pin them in widget/loader-release.json): " + ", ".join(pending))


def released_loader() -> tuple[str, str] | None:
    """The newest released widget.js version and its SRI value, for a snippet (API-033). A version
    that can still change never goes into one: an institution's page pins it for good."""
    data = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    files = loader_files()
    released = [version for version, entry in data.items() if entry["released"] is True]
    if not released:
        return None
    newest = max(released, key=lambda version: int(version[1:]))
    return newest, files[newest][1]


@lru_cache(maxsize=1)
def loader_files() -> dict[str, tuple[bytes, str]]:
    """Every published widget.js version and its SRI value (`v1` -> `v1/widget.js`). A file that
    does not match its manifest entry is never served: the server refuses to start using any."""
    data = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data:
        raise RuntimeError("widget loader manifest is malformed")
    files: dict[str, tuple[bytes, str]] = {}
    for version, entry in data.items():
        if not (
            isinstance(version, str)
            and _VERSION.fullmatch(version)
            and isinstance(entry, dict)
            and entry.get("file") == f"{version}/widget.js"
            and _INTEGRITY.fullmatch(entry.get("integrity", ""))
            and isinstance(entry.get("released"), bool)
        ):
            raise RuntimeError("widget loader manifest is malformed")
        body = (STATIC / version / "widget.js").read_bytes()
        actual = "sha384-" + base64.b64encode(hashlib.sha384(body).digest()).decode("ascii")
        if actual != entry["integrity"]:
            raise RuntimeError("widget loader does not match its manifest")
        files[version] = (body, actual)
    return files


def readable_headers(origin: str | None) -> dict[str, str]:
    """The CORS header for a theme refusal (404, 429, 503): only for a well-formed origin, echoed
    as is (no value from the request can add a header or a directive of its own). Readable, a
    refusal tells widget.js "no button here" (404) or "busy, draw the default one" (429/503)
    apart from a failure the browser hides (a 5xx from elsewhere, a network error), on which the
    loader also draws the default button. A refusal names no widget and holds no data."""
    if origin is None or not _SITE.fullmatch(origin):
        return {}
    return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}


def admits(origin: str | None, allowed_origins: list[str]) -> bool:
    """Whether the theme goes to this page: its Origin is exactly one of the widget's sites
    (stored canonical, and browsers send Origin in that same form)."""
    return origin is not None and origin in allowed_origins


async def _throttle(request: Request) -> None:
    """IP-limited; the refusal is readable cross-origin (readable_headers)."""
    state = request.app.state
    origin = request.headers.get("origin")
    readable = readable_headers(origin)
    ip_key = state.sessions.ip_key(client_ip(request))
    if ip_key is None:
        raise ProblemError(503, "service_degraded", readable)
    decision = await state.limiter.hit(
        f"widget_theme:ip:{ip_key}", limit=state.settings.widget_theme_ip_limit_per_minute, window=THEME_WINDOW
    )
    if not decision.allowed:
        raise ProblemError(429, "rate_limited", {**decision.headers(), **readable})


@router.get("/{version}/widget.js", responses={404: PROBLEM})
async def widget_loader(request: Request, version: Annotated[str, Path(max_length=40)]) -> Response:
    # PUBLIC ENDPOINT: the embed script, the same static file for every site; pinned by SRI in the snippet.
    require_chat_origin(request)
    found = loader_files().get(version)
    if found is None:
        raise ProblemError(404, "not_found")
    body, _ = found
    return Response(
        body,
        media_type="text/javascript; charset=utf-8",
        headers={
            # A version's file never changes once released (widget/loader-release.json).
            "Cache-Control": f"public, max-age={LOADER_MAX_AGE}",
            "Access-Control-Allow-Origin": "*",
            "Cross-Origin-Resource-Policy": "cross-origin",
        },
    )


@router.get("/v1/config/{widget_id}", responses={404: PROBLEM, 429: PROBLEM, 503: PROBLEM})
async def widget_theme(request: Request, widget_id: Annotated[str, Path(max_length=40)]) -> JSONResponse:
    # PUBLIC ENDPOINT: the button's color and side, only for a page on one of the widget's allowed sites. IP-limited, generic 404.
    require_chat_origin(request)
    await _throttle(request)
    origin = request.headers.get("origin")
    readable = readable_headers(origin)
    try:
        view = await request.app.state.widgets.embed_view(widget_id)
    except ProblemError as error:
        raise ProblemError(error.status, error.code, {**error.headers, **readable}) from None
    # Exact match with the stored canonical origins: browsers send Origin in that same form.
    if not admits(origin, view.allowed_origins):
        raise ProblemError(404, "not_found", readable)
    theme = view.theme
    return JSONResponse(
        {
            "primary_color": theme.primary_color,
            "on_primary": ON_PRIMARY,
            "position": theme.position,
            "default_language": theme.default_language,
        },
        headers={
            "Access-Control-Allow-Origin": origin,
            "Vary": "Origin",
            "Cache-Control": f"private, max-age={THEME_MAX_AGE}",
        },
    )
