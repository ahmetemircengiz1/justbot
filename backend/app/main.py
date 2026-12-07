"""Application factory (ARC-040, SEC-104)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from app.clock import system_clock
from app.config import Environment, Settings, get_settings
from app.db import create_database
from app.errors import install_error_handlers
from app.logging_setup import configure_logging
from app.middleware import RequestContextMiddleware
from app.providers import Providers, build_providers
from app.redis_client import create_redis, redis_ping
from app.security.route_auth import route_auth_violations
from app.routers import health, panel_sessions
from app.services import http
from app.services.auth.sessions import SessionService


def create_app(settings: Settings | None = None, providers: Providers | None = None) -> FastAPI:
    """Build the app. Settings validation (weak secrets refused) happens before anything starts."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        _enforce_route_auth(app, settings)
        # Built first: a failure here must not leave the DB pool or HTTP client open.
        app.state.providers = providers if providers is not None else build_providers(settings)

        async def providers_ready() -> bool:
            return app.state.providers is not None

        app.state.health_checks.setdefault("providers", providers_ready)
        # Each resource registers its own cleanup as soon as it exists: a failure while
        # starting a later one, or while closing any one, still closes all the others.
        async with AsyncExitStack() as resources:
            await http.start_client(
                settings.outbound_allowed_hosts,
                settings.outbound_timeout_seconds,
                settings.outbound_max_response_bytes,
            )
            resources.push_async_callback(http.close_client)
            db = create_database(
                settings.database_url(),
                pool_size=settings.postgres_pool_size,
                max_overflow=settings.postgres_max_overflow,
                statement_timeout_ms=settings.postgres_statement_timeout_ms,
            )
            resources.push_async_callback(db.dispose)
            app.state.db = db
            app.state.health_checks.setdefault("postgres", db.ping)
            # Read through app.state so tests can freeze or advance the clock after startup.
            app.state.sessions = SessionService.from_settings(settings, db, lambda: app.state.clock())
            redis = create_redis(settings)
            resources.push_async_callback(redis.aclose)
            app.state.redis = redis

            async def redis_ready() -> bool:
                return await redis_ping(redis)

            app.state.health_checks.setdefault("redis", redis_ready)
            yield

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
    app.state.clock = system_clock
    install_error_handlers(app)
    app.add_middleware(
        RequestContextMiddleware,
        hsts=settings.is_production,
        csp_exempt_prefixes=("/docs",) if docs else (),
        no_store_prefixes=("/admin/api",),
    )
    app.include_router(health.router)
    app.include_router(panel_sessions.router)
    _enforce_route_auth(app, settings)
    return app


def _enforce_route_auth(app: FastAPI, settings: Settings) -> None:
    """Default-deny (SEC-001): outside local/test an unprotected route stops the boot.
    Runs in create_app and again at lifespan startup, so routes added after
    create_app are checked too. Locally the route table test reports instead."""
    if settings.justbot_env in (Environment.LOCAL, Environment.TEST):
        return
    problems = route_auth_violations(app)
    if problems:
        raise RuntimeError("unprotected routes: " + "; ".join(problems))
