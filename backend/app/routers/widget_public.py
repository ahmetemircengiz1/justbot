"""Chat gate: a widget's public config (Spec 05 §3, API-002, SEC-062).

What the hosted chat page needs to draw itself: theme, languages, bot cards and the privacy
notice link. Nothing secret, so it may be cached for 60 seconds; limited per client address.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.errors import ProblemError
from app.security.panel_auth import client_ip
from app.services.widgets.service import PublicConfig

router = APIRouter(prefix="/v1/widget", tags=["widget"])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {404: PROBLEM, 429: PROBLEM, 503: PROBLEM}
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


class WidgetConfigOut(BaseModel):
    id: str
    name: str
    theme: ConfigThemeOut
    privacy_url: str
    auto_routing: bool
    direct_access: bool
    languages: list[str]
    bots: list[BotCardOut]


def config_out(config: PublicConfig) -> WidgetConfigOut:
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
    body = config_out(await request.app.state.widgets.public_config(widget_id))
    return JSONResponse(body.model_dump(), headers={"Cache-Control": CACHE_CONTROL})  # type: ignore[return-value]
