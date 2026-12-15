"""widget.js, the embed loader (Spec 05 section 5.1, API-030, SEC-103, #98), and its button theme.

Both live on the chat origin. widget.js is the committed build of `widget/src/loader`
(app/static/loader, rebuilt and compared in CI) at a versioned path; the institution's snippet pins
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
THEME_WINDOW = timedelta(minutes=1)
LOADER_MAX_AGE = 3600
THEME_MAX_AGE = 300
PROBLEM = {"description": "Problem details (RFC 9457)"}


@lru_cache(maxsize=1)
def loader_file() -> tuple[bytes, str]:
    """widget.js v1 and its SRI value; a file that does not match its manifest is never served."""
    data = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    entry = data.get("v1") if isinstance(data, dict) else None
    if not (isinstance(entry, dict) and entry.get("file") == "widget.js" and _INTEGRITY.fullmatch(entry.get("integrity", ""))):
        raise RuntimeError("widget loader manifest is malformed")
    body = (STATIC / "widget.js").read_bytes()
    actual = "sha384-" + base64.b64encode(hashlib.sha384(body).digest()).decode("ascii")
    if actual != entry["integrity"]:
        raise RuntimeError("widget loader does not match its manifest")
    return body, actual


async def _throttle(request: Request) -> None:
    state = request.app.state
    ip_key = state.sessions.ip_key(client_ip(request))
    if ip_key is None:
        raise ProblemError(503, "service_degraded")
    decision = await state.limiter.hit(
        f"widget_theme:ip:{ip_key}", limit=state.settings.widget_config_ip_limit_per_minute, window=THEME_WINDOW
    )
    if not decision.allowed:
        raise ProblemError(429, "rate_limited", decision.headers())


@router.get("/v1/widget.js", responses={404: PROBLEM})
async def widget_loader(request: Request) -> Response:
    # PUBLIC ENDPOINT: the embed script, the same static file for every site; pinned by SRI in the snippet.
    require_chat_origin(request)
    body, _ = loader_file()
    return Response(
        body,
        media_type="text/javascript; charset=utf-8",
        headers={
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
    view = await request.app.state.widgets.embed_view(widget_id)
    # Exact match with the stored canonical origins: browsers send Origin in that same form.
    if origin is None or origin not in view.allowed_origins:
        raise ProblemError(404, "not_found")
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
