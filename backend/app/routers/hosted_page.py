"""The hosted chat page (Spec 05 section 5.2, #97): `/w/{widget_id}` and its built assets.

The page is the committed build of `widget/` (app/static/chat, rebuilt and compared in CI). Its
answer carries a Content-Security-Policy made for the widget (SEC-100): scripts and styles from
this origin only, API calls to the API origin only, and `frame-ancestors` naming exactly the
widget's allowed origins, so the browser refuses to load it in a frame anywhere else. Turnstile
runs in the page (SEC-064): its script and frame come from challenges.cloudflare.com, the one
outside origin allowed (decision record 2026-12-15-barindirilan-sohbet-sayfasi).
"""

from __future__ import annotations

import html
import json
import re
from datetime import timedelta
from functools import lru_cache
from pathlib import Path as FilePath
from typing import Annotated

from fastapi import APIRouter, Path, Request
from fastapi.responses import FileResponse, HTMLResponse

from app.errors import ProblemError
from app.security.panel_auth import client_ip

router = APIRouter(prefix="/w", tags=["hosted-page"])

STATIC = FilePath(__file__).resolve().parent.parent / "static" / "chat"
TURNSTILE = "https://challenges.cloudflare.com"
_ORIGIN = re.compile(r"^https?://[A-Za-z0-9.-]{1,253}(:\d{1,5})?$")
_ASSET = re.compile(r"^app\.[0-9a-f]{16}\.(js|css)$")
PAGE_WINDOW = timedelta(minutes=1)
PROBLEM = {"description": "Problem details (RFC 9457)"}


@lru_cache(maxsize=1)
def manifest() -> dict[str, str]:
    """The built files' names (content-hashed by widget/build.mjs)."""
    data = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    if not (isinstance(data, dict) and _ASSET.fullmatch(data.get("js", "")) and _ASSET.fullmatch(data.get("css", ""))):
        raise RuntimeError("hosted page manifest is malformed")
    return {"js": data["js"], "css": data["css"]}


def content_security_policy(api_origin: str, frame_origins: list[str]) -> str:
    """SEC-100, per widget. Only well-formed origins are named: a stored value can never add a
    directive of its own."""
    ancestors = [o for o in frame_origins if _ORIGIN.fullmatch(o)]
    return "; ".join(
        [
            "default-src 'none'",
            f"script-src 'self' {TURNSTILE}",
            "style-src 'self'",
            "img-src 'self' data:",
            f"connect-src {api_origin}",
            f"frame-src {TURNSTILE}",
            "font-src 'self'",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors " + (" ".join(ancestors) if ancestors else "'none'"),
        ]
    )


def page(api_origin: str) -> str:
    files = manifest()
    api = html.escape(api_origin, quote=True)
    return (
        "<!doctype html>\n"
        '<html lang="tr"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        f'<meta name="justbot-api" content="{api}">'
        "<title>justbot</title>"
        f'<link rel="stylesheet" href="/w/assets/{files["css"]}">'
        "</head><body>"
        '<div id="jb-root"></div>'
        f'<script src="/w/assets/{files["js"]}" defer></script>'
        "</body></html>\n"
    )


def require_chat_origin(request: Request) -> None:
    """The page lives on the chat origin alone. Served on the API or panel host it would run
    Turnstile's script and render answers beside the panel's session (SEC-100, SEC-102): any
    other host gets the generic 404. The proxy in front must pass the Host on unchanged."""
    if not host_matches(request.headers.get("host") or "", request.app.state.chat_origin):
        raise ProblemError(404, "not_found")


def host_matches(host: str, chat_origin: str) -> bool:
    """Whether a Host header names the canonical chat origin: case, a trailing dot and the
    scheme's default port written out make no difference."""
    scheme, expected = chat_origin.split("://", 1)
    default = ":443" if scheme == "https" else ":80"
    seen = host.strip().lower()
    if seen.endswith(default):
        seen = seen[: -len(default)]
    name, colon, port = seen.rpartition(":") if not seen.endswith("]") and ":" in seen else (seen, "", "")
    seen = name.rstrip(".") + colon + port
    return seen == expected.lower()


async def _throttle(request: Request) -> None:
    state = request.app.state
    ip_key = state.sessions.ip_key(client_ip(request))
    if ip_key is None:
        raise ProblemError(503, "service_degraded")
    decision = await state.limiter.hit(
        f"widget_page:ip:{ip_key}", limit=state.settings.widget_config_ip_limit_per_minute, window=PAGE_WINDOW
    )
    if not decision.allowed:
        raise ProblemError(429, "rate_limited", decision.headers())


@router.get("/assets/{name}", responses={404: PROBLEM})
async def hosted_asset(request: Request, name: Annotated[str, Path(max_length=40)]) -> FileResponse:
    # PUBLIC ENDPOINT: the hosted page's own built script and style, the same for everyone.
    require_chat_origin(request)
    files = manifest()
    if name not in (files["js"], files["css"]):
        raise ProblemError(404, "not_found")
    media = "text/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8"
    # Content-hashed names: a new build is a new name, so the old one may be cached for good.
    return FileResponse(STATIC / name, media_type=media, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.get("/{widget_id}", response_class=HTMLResponse, responses={404: PROBLEM, 429: PROBLEM, 503: PROBLEM})
async def hosted_page(request: Request, widget_id: Annotated[str, Path(max_length=40)]) -> HTMLResponse:
    # PUBLIC ENDPOINT: the chat page itself, no data; it may be framed only by the widget's allowed origins. IP-limited, generic 404.
    require_chat_origin(request)
    await _throttle(request)
    origins = await request.app.state.widgets.frame_origins(widget_id)
    settings = request.app.state.settings
    return HTMLResponse(
        page(settings.public_api_origin),
        headers={
            "Content-Security-Policy": content_security_policy(settings.public_api_origin, origins),
            "Cache-Control": "no-cache",
        },
    )
