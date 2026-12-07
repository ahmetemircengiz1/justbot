"""Application factory (ARC-040, SEC-104)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import Settings, get_settings
from app.errors import install_error_handlers
from app.logging_setup import configure_logging
from app.middleware import RequestContextMiddleware
from app.routers import health
from app.services import http


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Settings validation (weak secrets refused) happens before anything starts."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await http.start_client(
            settings.outbound_allowed_hosts,
            settings.outbound_timeout_seconds,
            settings.outbound_max_response_bytes,
        )
        try:
            yield
        finally:
            await http.close_client()

    docs = settings.expose_api_docs
    app = FastAPI(
        title="justbot",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.health_checks = {}
    install_error_handlers(app)
    app.add_middleware(
        RequestContextMiddleware,
        hsts=settings.is_production,
        csp_exempt_prefixes=("/docs",) if docs else (),
    )
    app.include_router(health.router)
    return app
