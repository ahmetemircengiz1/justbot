# covers: SEC-001, CON-027
"""Default-deny route table: every route is authenticated or explicitly public."""

from __future__ import annotations

import pytest
from fastapi import APIRouter, Depends, FastAPI

from app.config import Environment, Settings
from app.security.route_auth import auth_dependency, route_auth_violations
from tests.conftest import make_strong_secrets


def production_like_app() -> FastAPI:
    from app.main import create_app

    return create_app(
        Settings(
            justbot_env=Environment.STAGING,
            public_api_origin="https://a.example.edu",
            public_chat_origin="https://c.example.edu",
            public_panel_origin="https://p.example.edu",
            provider_mode="real",
            llm_model_id="test-llm-001",
            embedding_model_id="test-embedding-001",
            **make_strong_secrets(),
        )
    )


def test_real_route_table_is_clean() -> None:
    app = production_like_app()
    assert route_auth_violations(app) == []
    from app.security.route_auth import iter_routes

    paths = {e.path for e in iter_routes(app.routes)}
    assert {"/health", "/health/deep"} <= paths


def test_unmarked_unauthenticated_route_is_red() -> None:
    app = FastAPI()
    router = APIRouter()

    @router.get("/leaky")
    async def leaky() -> dict[str, str]:
        return {"secret": "data"}

    app.include_router(router)
    problems = route_auth_violations(app)
    assert len(problems) == 1 and "/leaky" in problems[0]


def test_public_marker_needs_a_real_reason() -> None:
    app = FastAPI()

    @app.get("/thin")
    async def thin() -> None:
        # PUBLIC ENDPOINT: ok
        return None

    @app.get("/explained")
    async def explained() -> None:
        # PUBLIC ENDPOINT: static legal text shown before login
        return None

    problems = route_auth_violations(app)
    assert [p.split(":")[0] for p in problems] == ["GET /thin"]


def test_transitive_auth_dependency_counts() -> None:
    @auth_dependency
    async def gate() -> str:
        return "user"

    async def current_user(user: str = Depends(gate)) -> str:
        return user

    app = FastAPI()

    @app.get("/me")
    async def me(user: str = Depends(current_user)) -> dict[str, str]:
        return {"user": user}

    assert route_auth_violations(app) == []


def test_hidden_route_is_red_even_when_authenticated() -> None:
    @auth_dependency
    async def gate() -> None:
        return None

    app = FastAPI()

    @app.get("/internal", include_in_schema=False, dependencies=[Depends(gate)])
    async def internal() -> None:
        return None

    problems = route_auth_violations(app)
    assert len(problems) == 1 and "hidden" in problems[0]


def test_staging_refuses_to_boot_with_unprotected_route(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import health

    @health.router.get("/health/leak")
    async def leak() -> dict[str, str]:
        return {"x": "y"}

    try:
        with pytest.raises(RuntimeError, match="/health/leak"):
            production_like_app()
    finally:
        health.router.routes[:] = [r for r in health.router.routes if getattr(r, "path", "") != "/health/leak"]


def test_include_level_dependency_counts_and_prefix_is_seen() -> None:
    @auth_dependency
    async def gate() -> None:
        return None

    router = APIRouter()

    @router.get("/items")
    async def items() -> list[int]:
        return []

    app = FastAPI()
    app.include_router(router, prefix="/v1", dependencies=[Depends(gate)])
    from app.security.route_auth import iter_routes

    assert route_auth_violations(app) == []
    assert "/v1/items" in {e.path for e in iter_routes(app.routes)}


def test_raw_starlette_route_is_red() -> None:
    from starlette.responses import PlainTextResponse

    async def raw(request) -> PlainTextResponse:
        return PlainTextResponse("x")

    app = FastAPI(openapi_url=None)
    app.add_route("/raw", raw)
    problems = route_auth_violations(app)
    assert len(problems) == 1 and "not a FastAPI APIRoute" in problems[0]
