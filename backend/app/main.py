"""Application factory (ARC-040, SEC-104)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import Settings, get_settings
from app.db import create_database
from app.errors import install_error_handlers
from app.logging_setup import configure_logging
from app.middleware import RequestContextMiddleware
from app.providers import Providers, build_providers
from app.redis_client import create_redis, redis_ping
from app.routers import health
from app.services import http


def create_app(settings: Settings | None = None, providers: Providers | None = None) -> FastAPI:
    """Build the app. Settings validation (weak secrets refused) happens before anything starts."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Built first: a failure here must not leave the DB pool or HTTP client open.
        app.state.providers = providers if providers is not None else build_providers(settings)

        async def providers_ready() -> bool:
            return app.state.providers is not None

        app.state.health_checks.setdefault("providers", providers_ready)
        await http.start_client(
            settings.outbound_allowed_hosts,
            settings.outbound_timeout_seconds,
            settings.outbound_max_response_bytes,
        )
        db = create_database(
            settings.database_url(),
            pool_size=settings.postgres_pool_size,
            max_overflow=settings.postgres_max_overflow,
            statement_timeout_ms=settings.postgres_statement_timeout_ms,
        )
        app.state.db = db
        app.state.health_checks.setdefault("postgres", db.ping)
        redis = create_redis(settings)
        app.state.redis = redis

        async def redis_ready() -> bool:
            return await redis_ping(redis)

        app.state.health_checks.setdefault("redis", redis_ready)
        try:
            yield
        finally:
            await redis.aclose()
            await db.dispose()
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
