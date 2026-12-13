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
            provider_mode="real", gemini_api_key="test-key",
            llm_model_id="gemini-3-test-llm-001",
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


@pytest.mark.parametrize(
    "body",
    [
        '    """Not a # PUBLIC ENDPOINT: reserved for admins only, see docs."""\n    return None\n',
        '    note = "# PUBLIC ENDPOINT: string literal, not a comment"\n    return None\n',
        "    x = 1\n    # PUBLIC ENDPOINT: comment after the first statement does not count\n    return None\n",
        "    def helper() -> None:\n        # PUBLIC ENDPOINT: nested helper comment does not count\n        return None\n\n    return None\n",
    ],
)
def test_marker_outside_a_leading_body_comment_is_ignored(body: str, tmp_path, monkeypatch) -> None:
    import importlib
    import sys

    (tmp_path / "fake_marker_mod.py").write_text("async def handler() -> None:\n" + body, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("fake_marker_mod", None)
    mod = importlib.import_module("fake_marker_mod")
    app = FastAPI()
    app.add_api_route("/x", mod.handler)
    assert len(route_auth_violations(app)) == 1


def test_marker_after_docstring_counts() -> None:
    app = FastAPI()

    @app.get("/legal")
    async def legal() -> None:
        """Static legal text."""
        # PUBLIC ENDPOINT: static legal text shown before login
        return None

    assert route_auth_violations(app) == []


def test_websocket_with_auth_dependency_is_accepted_and_without_is_red() -> None:
    from fastapi import WebSocket

    @auth_dependency
    async def gate() -> None:
        return None

    app = FastAPI()

    @app.websocket("/ws/ok", dependencies=[Depends(gate)])
    async def ok(ws: WebSocket) -> None:
        await ws.close()

    @app.websocket("/ws/open")
    async def open_ws(ws: WebSocket) -> None:
        await ws.close()

    problems = route_auth_violations(app)
    assert len(problems) == 1 and "/ws/open" in problems[0]


def test_route_added_after_create_app_is_caught_at_startup() -> None:
    import anyio

    app = production_like_app()

    @app.get("/late")
    async def late() -> None:
        return None

    async def start() -> None:
        async with app.router.lifespan_context(app):
            pass

    with pytest.raises(RuntimeError, match="/late"):
        anyio.run(start)


def test_gate_is_tied_to_environment_not_docs_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import Settings

    monkeypatch.setattr(Settings, "expose_api_docs", property(lambda self: True))
    from app.routers import health

    @health.router.get("/health/leak2")
    async def leak() -> None:
        return None

    try:
        with pytest.raises(RuntimeError, match="/health/leak2"):
            production_like_app()
    finally:
        health.router.routes[:] = [r for r in health.router.routes if getattr(r, "path", "") != "/health/leak2"]
