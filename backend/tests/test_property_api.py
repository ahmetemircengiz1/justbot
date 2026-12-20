# covers: CON-031, SEC-104
"""Every endpoint in the OpenAPI schema is fuzzed: no 500, no escaped exception,
undocumented 5xx are failures, every error is a generic problem+json."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

import anyio.from_thread
import httpx
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.openapi_strategies import GeneratedRequest, operations, requests

PER_OPERATION_MIN = 10
FUZZ = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow], deadline=None)


@dataclass
class _SyncClient:
    """Drives an ASGI app from synchronous Hypothesis tests: the app, its lifespan
    and the async client live on one event loop in a portal thread."""

    portal: anyio.from_thread.BlockingPortal
    client: httpx.AsyncClient

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return self.portal.call(partial(self.client.request, method, url, **kwargs))


def _operation(doc: dict[str, Any], req: GeneratedRequest) -> dict[str, Any]:
    """The documented operation that answers the request: its own template's, or, for a method that
    template lacks, the one whose path parameter takes the same path (DELETE .../sources/files is
    the source named "files")."""
    method = req.method.lower()
    own = doc["paths"].get(req.template, {}).get(method)
    if own is not None:
        return own
    for template, operations_of in doc["paths"].items():
        shape = re.sub(r"\\\{[^/]+?\\\}", "[^/]+", re.escape(template))
        if method in operations_of and re.fullmatch(shape, req.path):
            return operations_of[method]
    return {}


def _check(client: _SyncClient, doc: dict[str, Any], req: GeneratedRequest, leaks: list[str]) -> None:
    # Bytes, so latin-1 header values reach the app as a real client could send them.
    headers = {k: v.encode("latin-1") for k, v in req.headers.items()}
    r = client.request(req.method, req.path, params=req.query, headers=headers, content=req.content)
    where = f"{req.method} {req.template} -> {r.status_code}"
    assert r.status_code != 500, where
    documented = _operation(doc, req).get("responses", {})
    is_documented = str(r.status_code) in documented
    if r.status_code >= 500:
        assert is_documented, f"undocumented {where}"
    # 4xx are always generic problems (FastAPI documents 422 itself, so "documented"
    # cannot exempt it); only a 5xx we document ourselves may carry its own body.
    if r.status_code >= 400 and not (r.status_code >= 500 and is_documented) and req.method != "HEAD":
        assert r.headers["content-type"].startswith("application/problem+json"), where
        assert "request_id" in r.json(), where
    for secret in leaks:
        assert secret not in r.text, f"secret echoed by {where}"
    assert "Traceback" not in r.text and "sqlalchemy" not in r.text.lower(), where


@contextmanager
def _client(app) -> Iterator[_SyncClient]:
    with anyio.from_thread.start_blocking_portal() as portal:
        with portal.wrap_async_context_manager(app.router.lifespan_context(app)):
            client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
            try:
                yield _SyncClient(portal, client)
            finally:
                portal.call(client.aclose)


def _fuzz(app, token: str, leaks: list[str]) -> None:
    doc = app.openapi()
    # Valid CSRF proof is offered often, so state-changing routes are fuzzed past the 403.
    known = {
        "x-internal-token": [token],
        "x-justbot-csrf": ["1"],
        "origin": [app.state.settings.public_panel_origin],
    }
    with _client(app) as client:
        ops = operations(doc)
        assert ops, "schema lists no operations"
        # Every operation gets its own budget: a draw over all of them is skewed under
        # derandomize, so a rarely drawn route could go unfuzzed as the schema grows.
        per_operation = max(PER_OPERATION_MIN, settings.default.max_examples // len(ops))
        for operation in ops:
            _fuzz_operation(client, doc, known, leaks, operation, per_operation)


def _fuzz_operation(client, doc, known, leaks, operation, budget: int) -> None:
    @settings(FUZZ, max_examples=budget)
    @given(data=st.data())
    def run(data: st.DataObject) -> None:
        _check(client, doc, data.draw(requests(doc, known, operation)), leaks)

    run()


def _unwired_app(strong_secrets: dict[str, str]):
    """App without real infrastructure: the health checks are stubs (one healthy,
    one failing, one raising) so both the 200 and the 503 paths are fuzzed."""
    from app.config import Environment, Settings
    from app.main import create_app

    app = create_app(Settings(justbot_env=Environment.TEST, **strong_secrets))

    async def ok() -> bool:
        return True

    async def down() -> bool:
        return False

    async def broken() -> bool:
        raise ConnectionError("simulated")

    app.state.health_checks.update({"postgres": ok, "redis": down, "broken": broken})
    return app


def test_api_survives_fuzzing_without_infrastructure(strong_secrets: dict[str, str], monkeypatch) -> None:
    import app.main as main_module

    class _Inert:
        async def ping(self) -> bool:
            return True

        async def dispose(self) -> None:
            return None

        async def aclose(self) -> None:
            return None

        # Redis is "down": every limiter call fails, so limited routes must answer 503.
        def register_script(self, _script: str):
            async def run(*_args, **_kwargs):
                raise ConnectionError("simulated redis outage")

            return run

        async def hget(self, *_args, **_kwargs):
            raise ConnectionError("simulated redis outage")

        async def delete(self, *_args, **_kwargs):
            raise ConnectionError("simulated redis outage")

    monkeypatch.setattr(main_module, "create_database", lambda *a, **k: _Inert())
    monkeypatch.setattr(main_module, "create_redis", lambda *a, **k: _Inert())
    _fuzz(_unwired_app(strong_secrets), strong_secrets["health_deep_token"], list(strong_secrets.values()))


@pytest.mark.db
@pytest.mark.redis
def test_api_survives_fuzzing_against_real_stack(pg, redis_client, redis_settings) -> None:
    from app.config import Environment, Settings
    from app.main import create_app
    from tests.conftest import make_strong_secrets

    values = make_strong_secrets()
    values["postgres_app_password"] = pg.passwords.app
    values["redis_password"] = redis_settings.redis_password.get_secret_value()
    app = create_app(
        Settings(
            justbot_env=Environment.TEST,
            redis_host=redis_settings.redis_host,
            redis_port=redis_settings.redis_port,
            redis_db=redis_settings.redis_db,
            postgres_host=pg.superuser["host"],
            postgres_port=pg.superuser["port"],
            postgres_db=pg.name,
            **values,
        )
    )
    _fuzz(app, values["health_deep_token"], list(values.values()))


def test_generator_reaches_every_operation(strong_secrets: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Acceptance: a new endpoint enters the fuzzer without being listed anywhere."""
    from fastapi import Depends

    from app.routers.health import require_internal_token

    app = _unwired_app(strong_secrets)

    @app.post("/probe/{item_id}", dependencies=[Depends(require_internal_token)])
    async def probe(item_id: int, q: str | None = None) -> dict[str, int]:
        return {"item_id": item_id}

    doc = app.openapi()
    templates = {t for _, t, _ in operations(doc)}
    assert {"/health", "/health/deep", "/probe/{item_id}"} <= templates

    # Drive the real fuzz loop and record what it sends: every operation of the schema,
    # the new probe included, must be requested.
    seen: set[str] = set()
    check = _check

    def recording(client, doc, req: GeneratedRequest, leaks) -> None:
        seen.add(req.template)
        check(client, doc, req, leaks)

    monkeypatch.setattr(sys.modules[__name__], "_check", recording)
    _fuzz(app, strong_secrets["health_deep_token"], [])
    assert seen == templates


def test_fuzzer_catches_a_crashing_endpoint(strong_secrets: dict[str, str]) -> None:
    """Mutation check: the property test is not vacuous."""
    app = _unwired_app(strong_secrets)

    @app.get("/crash")
    async def crash(q: str | None = None) -> dict[str, str]:
        # PUBLIC ENDPOINT: test-only probe that crashes on purpose.
        if q:
            raise ZeroDivisionError("boom")
        return {}

    with pytest.raises(AssertionError, match="/crash -> 500"):
        _fuzz(app, strong_secrets["health_deep_token"], [])


def test_fuzzer_rejects_non_problem_validation_errors(strong_secrets: dict[str, str]) -> None:
    """A 422 in FastAPI's default shape (echoes input, not problem+json) must turn the test red."""
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse

    app = _unwired_app(strong_secrets)

    async def default_shape(request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "x"}, status_code=422)

    app.add_exception_handler(RequestValidationError, default_shape)

    @app.get("/typed/{n}")
    async def typed(n: int) -> dict[str, int]:
        # PUBLIC ENDPOINT: test-only probe with a typed path parameter.
        return {"n": n}

    with pytest.raises(AssertionError, match="-> 422"):
        _fuzz(app, strong_secrets["health_deep_token"], [])
