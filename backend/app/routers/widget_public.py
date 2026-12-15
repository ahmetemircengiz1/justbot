"""Chat gate: a widget's public config and its sessions (Spec 05 §3, SEC-062, SEC-064, SEC-092).

The config is what the hosted chat page needs to draw itself: theme, languages, bot cards, the
privacy notice link and how to run the human check. Nothing secret, so it may be cached for
60 seconds; limited per client address. A session is opened with the publishable key, the
embedding page's origin, the page's random subject id and a Turnstile token, and renewed
silently with the session token itself (`Authorization: Bearer`).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.errors import ProblemError
from app.security.panel_auth import client_ip
from app.services.widgets.service import PublicConfig
from app.services.widgets.sessions import TOKEN_LENGTH, IssuedSession

router = APIRouter(prefix="/v1/widget", tags=["widget"])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {404: PROBLEM, 429: PROBLEM, 503: PROBLEM}
SESSION_ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 429: PROBLEM, 503: PROBLEM}
WidgetId = Annotated[str, Path(min_length=1, max_length=40)]
CONFIG_WINDOW = timedelta(minutes=1)
CACHE_CONTROL = "public, max-age=60"


class ConfigThemeOut(BaseModel):
    primary_color: str
    on_primary: str
    position: Literal["right", "left"]
    default_language: Literal["tr", "en"]


class BotCardOut(BaseModel):
    id: str
    name: str
    description: str
    sample_questions: list[str]
    languages: list[str]


class HumanCheckOut(BaseModel):
    mode: Literal["invisible", "always"]
    site_key: str  # Turnstile's public site key; empty where none is configured


class WidgetConfigOut(BaseModel):
    id: str
    name: str
    theme: ConfigThemeOut
    privacy_url: str
    auto_routing: bool
    direct_access: bool
    languages: list[str]
    bots: list[BotCardOut]
    human_check: HumanCheckOut


class SessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64)
    # The embedding page's origin (`location.ancestorOrigins` / `document.referrer`); null when
    # the hosted page is opened directly (link, QR, mobile WebView).
    # The embedding page's origin, or its `document.referrer` URL (reduced to the origin).
    embed_origin: str | None = Field(default=None, max_length=2048)
    subject_id: str = Field(min_length=1, max_length=64)
    human_check_token: str = Field(min_length=1, max_length=2048)


class UsageOut(BaseModel):
    remaining: int
    resets_at: datetime | None  # None: no question counted yet


class SessionOut(BaseModel):
    session_token: str
    expires_at: datetime
    expires_in: int  # seconds from now; clients time the refresh with it (their clock may be off)
    usage: UsageOut


def session_out(issued: IssuedSession) -> JSONResponse:
    body = SessionOut(
        session_token=issued.token,
        expires_at=issued.expires_at,
        expires_in=issued.expires_in,
        usage=UsageOut(remaining=issued.remaining, resets_at=issued.resets_at),
    )
    # A credential: never stored by a cache on the way.
    return JSONResponse(body.model_dump(mode="json"), status_code=201, headers={"Cache-Control": "no-store"})


def bearer(authorization: str | None) -> str | None:
    if authorization is None or not authorization.startswith("Bearer "):
        return None
    token = authorization[len("Bearer ") :]
    return token if len(token) == TOKEN_LENGTH else None


def config_out(config: PublicConfig, site_key: str) -> WidgetConfigOut:
    return WidgetConfigOut(
        id=config.public_id,
        name=config.name,
        theme=ConfigThemeOut(
            primary_color=config.theme.primary_color,
            on_primary=config.on_primary,
            position=config.theme.position,  # type: ignore[arg-type]
            default_language=config.theme.default_language,  # type: ignore[arg-type]
        ),
        privacy_url=config.privacy_url,
        auto_routing=config.auto_routing,
        direct_access=config.direct_access,
        languages=config.languages,
        bots=[
            BotCardOut(id=b.public_id, name=b.name, description=b.description, sample_questions=b.sample_questions,
                       languages=b.languages)
            for b in config.bots
        ],
        human_check=HumanCheckOut(mode=config.human_check_mode, site_key=site_key),  # type: ignore[arg-type]
    )


async def _throttle(request: Request) -> None:
    state = request.app.state
    ip_key = state.sessions.ip_key(client_ip(request))
    if ip_key is None:
        raise ProblemError(503, "service_degraded")
    decision = await state.limiter.hit(
        f"widget_config:ip:{ip_key}", limit=state.settings.widget_config_ip_limit_per_minute, window=CONFIG_WINDOW
    )
    if not decision.allowed:
        raise ProblemError(429, "rate_limited", decision.headers())


@router.get("/{widget_id}/config", responses=ERRORS)
async def widget_config(request: Request, widget_id: WidgetId) -> WidgetConfigOut:
    # PUBLIC ENDPOINT: the widget's public look and bot cards, nothing secret; IP-limited, generic 404.
    await _throttle(request)
    config = await request.app.state.widgets.public_config(widget_id)
    settings = request.app.state.settings
    site_key = settings.turnstile_always_site_key if config.human_check_mode == "always" else settings.turnstile_site_key
    body = config_out(config, site_key)
    return JSONResponse(body.model_dump(), headers={"Cache-Control": CACHE_CONTROL})  # type: ignore[return-value]


@router.post("/sessions", status_code=201, responses=SESSION_ERRORS)
async def open_session(request: Request, body: SessionIn) -> SessionOut:
    # PUBLIC ENDPOINT: the publishable key, the chat origin, the embedding origin and a Turnstile token are the proof; IP-limited.
    issued = await request.app.state.widget_sessions.open(
        key=body.key,
        embed_origin=body.embed_origin,
        subject_id=body.subject_id,
        human_token=body.human_check_token,
        request_origin=request.headers.get("origin"),
        ip=client_ip(request),
    )
    return session_out(issued)  # type: ignore[return-value]


@router.post("/sessions/refresh", status_code=201, responses=SESSION_ERRORS)
async def refresh_session(
    request: Request, authorization: Annotated[str | None, Header(max_length=512)] = None
) -> SessionOut:
    # PUBLIC ENDPOINT: the session token in the Authorization header is the credential; chat origin only.
    issued = await request.app.state.widget_sessions.refresh(
        bearer(authorization), request_origin=request.headers.get("origin"), ip=client_ip(request)
    )
    return session_out(issued)  # type: ignore[return-value]
