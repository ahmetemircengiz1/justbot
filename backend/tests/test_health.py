# covers: OPS (Spec 07 §4), CON-027

from __future__ import annotations

import httpx


async def test_liveness_is_public(client: httpx.AsyncClient) -> None:
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


async def test_deep_health_hidden_without_token(client: httpx.AsyncClient) -> None:
    assert (await client.get("/health/deep")).status_code == 404
    assert (await client.get("/health/deep", headers={"x-internal-token": "wrong"})).status_code == 404


async def test_deep_health_with_token(app, client: httpx.AsyncClient) -> None:
    token = app.state.settings.health_deep_token.get_secret_value()

    async def ok() -> bool:
        return True

    app.state.health_checks = {"postgres": ok}
    r = await client.get("/health/deep", headers={"x-internal-token": token})
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "checks": {"postgres": "ok"}}


async def test_deep_health_reports_failure_as_503(app, client: httpx.AsyncClient) -> None:
    token = app.state.settings.health_deep_token.get_secret_value()

    async def broken() -> bool:
        raise ConnectionError("redis down")

    app.state.health_checks = {"redis": broken}
    r = await client.get("/health/deep", headers={"x-internal-token": token})
    assert r.status_code == 503
    assert r.json() == {"status": "degraded", "checks": {"redis": "fail"}}
    assert "redis down" not in r.text


async def test_hanging_check_times_out(app, client: httpx.AsyncClient, monkeypatch) -> None:
    import asyncio

    from app.routers import health

    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)
    token = app.state.settings.health_deep_token.get_secret_value()

    async def hang() -> bool:
        await asyncio.sleep(10)
        return True

    async def ok() -> bool:
        return True

    app.state.health_checks = {"postgres": hang, "redis": ok}
    r = await client.get("/health/deep", headers={"x-internal-token": token})
    assert r.status_code == 503
    assert r.json()["checks"] == {"postgres": "timeout", "redis": "ok"}
