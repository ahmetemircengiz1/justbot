# covers: ARC-001, ARC-041
"""Provider wiring at startup: fakes locally, a degraded-but-running service in real mode without adapters."""

from __future__ import annotations

import httpx
import pytest
from fastapi import APIRouter, Depends

from app.config import Environment, Settings
from tests.conftest import make_strong_secrets



def staging_settings() -> Settings:
    return Settings(
        justbot_env=Environment.STAGING,
        public_api_origin="https://a.example.edu",
        public_chat_origin="https://c.example.edu",
        public_panel_origin="https://p.example.edu",
        provider_mode="real", gemini_api_key="test-key",
        llm_model_id="gemini-3-test-llm-001",
        embedding_model_id="test-embedding-001",
        **make_strong_secrets(),
    )


async def test_staging_starts_without_adapters_and_reports_degraded() -> None:
    from app.main import create_app
    from app.providers import Providers, require_providers

    settings = staging_settings()
    token = settings.health_deep_token.get_secret_value()
    app = create_app(settings)
    router = APIRouter()

    @router.get("/needs-llm")
    async def needs_llm(providers: Providers = Depends(require_providers)) -> dict[str, str]:
        # PUBLIC ENDPOINT: test-only route that exercises the provider dependency.
        return {"model": providers.llm.model_id}

    app.include_router(router)
    async with app.router.lifespan_context(app):
        assert app.state.providers is None

        async def db_ok() -> bool:
            return True

        app.state.health_checks["postgres"] = db_ok
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            health = await c.get("/health")
            deep = await c.get("/health/deep", headers={"x-internal-token": token})
            needs = await c.get("/needs-llm")
    assert health.status_code == 200
    assert deep.status_code == 503 and deep.json()["checks"]["providers"] == "fail"
    assert needs.status_code == 503 and needs.json()["code"] == "service_degraded"


async def test_local_wires_fakes(settings) -> None:
    from app.main import create_app
    from app.providers.fakes import FakeLLM

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert isinstance(app.state.providers.llm, FakeLLM)
