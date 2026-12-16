"""The admin panel's page (Spec 05 section 6, #106): `/admin` and its built assets.

The page is the committed build of `panel/` (app/static/panel, rebuilt and compared in CI). It is
a static shell with no data: everything it shows comes from /admin/api behind the panel's
session. It is served on the panel origin's Host alone, with a Content-Security-Policy that lets
it load nothing but its own files and talk to nothing but its own origin, and it may never be
framed (SEC-100, SEC-101). Any path under /admin that is not an API call gets the same shell, so a
reload on /admin/account/sessions works; the panel's router decides what it shows.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path as FilePath

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse
from starlette.convertors import Convertor, register_url_convertor

from app.errors import ProblemError
from app.routers.hosted_page import host_matches

# No length limits on the path parameters: a limit is checked before the host, and its 422 would
# show the route on a host where it must look absent. Names are only compared with known files.
router = APIRouter(prefix="/admin", tags=["panel-page"])

STATIC = FilePath(__file__).resolve().parent.parent / "static" / "panel"
_ASSET = re.compile(r"^[A-Za-z0-9_-]{1,64}\.(js|css)$")
_REFERENCED = re.compile(r'(?:src|href)="/admin/assets/([^"]+)"')
_SCRIPT = re.compile(r"<script\b([^>]*)>", re.IGNORECASE)
PROBLEM = {"description": "Problem details (RFC 9457)"}

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "font-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)


@lru_cache(maxsize=1)
def assets() -> frozenset[str]:
    """The built files that may be served: well-formed names only, read once."""
    folder = STATIC / "assets"
    return frozenset(p.name for p in folder.iterdir() if p.is_file() and _ASSET.fullmatch(p.name))


@lru_cache(maxsize=1)
def shell() -> str:
    """The built index.html. Refused when it names a file that is not there or carries an inline
    script: the CSP would block it and the panel would be blank."""
    text = (STATIC / "index.html").read_text(encoding="utf-8")
    names = _REFERENCED.findall(text)
    if not names or any(name not in assets() for name in names):
        raise RuntimeError("panel build is incomplete: index.html names missing assets")
    if any("src=" not in attrs for attrs in _SCRIPT.findall(text)):
        raise RuntimeError("panel build carries an inline script")
    return text


def require_panel_origin(request: Request) -> None:
    """The panel lives on its own origin. On the API or chat host it would sit beside other
    origins' cookies and pages: any other host gets the generic 404."""
    if not host_matches(request.headers.get("host") or "", request.app.state.settings.public_panel_origin):
        raise ProblemError(404, "not_found")


# A panel screen's address: anything under /admin except the API and the built files. The page
# routes never match /admin/api/... or /admin/assets/...: there a missing route stays a 404, a
# wrong method on a real one a 405, and trailing-slash redirects keep working.
SHELL_PATH = r"(?!(?:api|assets)(?:/|$)).*"
_SHELL = re.compile(SHELL_PATH, re.DOTALL)


def is_shell_path(page: str) -> bool:
    """Whether /admin/{page} is a panel screen (the routes below match exactly these)."""
    return _SHELL.fullmatch(page) is not None


class ShellPathConvertor(Convertor[str]):
    regex = SHELL_PATH

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("panelscreen", ShellPathConvertor())


def _page() -> HTMLResponse:
    return HTMLResponse(shell(), headers={"Content-Security-Policy": CONTENT_SECURITY_POLICY, "Cache-Control": "no-cache"})


@router.get("/assets/{name}", responses={404: PROBLEM})
async def panel_asset(request: Request, name: str) -> FileResponse:
    # PUBLIC ENDPOINT: the panel's own built script and style, the same for everyone; no data.
    require_panel_origin(request)
    if name not in assets():
        raise ProblemError(404, "not_found")
    media = "text/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8"
    # Content-hashed names: a new build is a new name, so the old one may be cached for good.
    return FileResponse(STATIC / "assets" / name, media_type=media, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.get("", response_class=HTMLResponse, responses={404: PROBLEM})
async def panel_home(request: Request) -> HTMLResponse:
    # PUBLIC ENDPOINT: the panel's static shell (sign-in screen included); it holds no data.
    require_panel_origin(request)
    return _page()


@router.get("/{page:panelscreen}", response_class=HTMLResponse, responses={404: PROBLEM})
async def panel_page(request: Request, page: str) -> HTMLResponse:
    # PUBLIC ENDPOINT: the same static shell for any panel screen's address, so reloads work; no data.
    require_panel_origin(request)
    return _page()


OTHER_METHODS = ["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


@router.api_route("/assets/{name}", methods=OTHER_METHODS, responses={404: PROBLEM})
async def panel_asset_other_methods(request: Request, name: str) -> None:
    # PUBLIC ENDPOINT: answers nothing; another method on a built-file address is the generic 404, not a 405 that would reveal the route on any host.
    raise ProblemError(404, "not_found")


@router.api_route("", methods=OTHER_METHODS, responses={404: PROBLEM})
async def panel_home_other_methods(request: Request) -> None:
    # PUBLIC ENDPOINT: answers nothing; any other method on /admin is the generic 404, not a 405 that would reveal the page route on any host.
    raise ProblemError(404, "not_found")


@router.api_route("/{page:panelscreen}", methods=OTHER_METHODS, responses={404: PROBLEM})
async def panel_page_other_methods(request: Request, page: str) -> None:
    # PUBLIC ENDPOINT: answers nothing; an unknown non-GET path under /admin stays the generic 404, not a 405 that would reveal the page route on any host.
    raise ProblemError(404, "not_found")
