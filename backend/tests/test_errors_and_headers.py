# covers: API-003, API-004, SEC-101, SEC-104

from __future__ import annotations

import httpx
import pytest
from fastapi import APIRouter

PROBLEM = "application/problem+json"


async def test_unknown_route_is_problem_json(client: httpx.AsyncClient) -> None:
    r = await client.get("/nope", headers={"accept-language": "en"})
    assert r.status_code == 404
    assert r.headers["content-type"].startswith(PROBLEM)
    body = r.json()
    assert body["code"] == "not_found" and body["title"] == "Not found."
    assert body["request_id"] == r.headers["x-request-id"]


async def test_default_language_is_turkish(client: httpx.AsyncClient) -> None:
    r = await client.get("/nope")
    assert r.json()["title"] == "Kayıt bulunamadı."
    assert r.headers["content-language"] == "tr"


async def test_unhandled_exception_leaks_nothing(settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    router = APIRouter()

    @router.get("/boom")
    async def boom() -> None:
        raise RuntimeError("db " + "pass" + "word=" + "hun" + "ter2 at /srv/app/secret.py line 3")

    app.include_router(router)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/boom")
    assert r.status_code == 500
    assert r.headers["content-type"].startswith(PROBLEM)
    assert "hunter2" not in r.text and "secret.py" not in r.text and "RuntimeError" not in r.text
    assert r.json()["code"] == "internal"
    assert r.headers["x-request-id"]
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_validation_error_is_generic(settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    router = APIRouter()

    @router.get("/n/{value}")
    async def n(value: int) -> dict[str, int]:
        return {"value": value}

    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/n/not-a-number")
    assert r.status_code == 422
    assert r.json()["code"] == "invalid_request"
    assert "not-a-number" not in r.text


async def test_security_headers_present(client: httpx.AsyncClient) -> None:
    r = await client.get("/health")
    for name in ("x-content-type-options", "referrer-policy", "permissions-policy", "cross-origin-opener-policy", "content-security-policy", "x-frame-options"):
        assert name in r.headers
    assert "strict-transport-security" not in r.headers  # only in prod


@pytest.mark.parametrize("incoming", ["abc12345-trace", "a" * 64])
async def test_safe_request_id_is_echoed(client: httpx.AsyncClient, incoming: str) -> None:
    r = await client.get("/health", headers={"x-request-id": incoming})
    assert r.headers["x-request-id"] == incoming


@pytest.mark.parametrize("incoming", ["short", "x" * 65, "<script>alert(1)</script>", "id with spaces 123", "abcdefgh" + chr(9)])
async def test_unsafe_request_id_is_replaced(client: httpx.AsyncClient, incoming: str) -> None:
    r = await client.get("/health", headers={"x-request-id": incoming})
    assert r.headers["x-request-id"] != incoming
    assert len(r.headers["x-request-id"]) == 32


async def test_docs_disabled_outside_local(strong_secrets) -> None:
    from app.config import Environment, Settings
    from app.main import create_app

    s = Settings(
        justbot_env=Environment.STAGING,
        public_api_origin="https://a.example.edu",
        public_chat_origin="https://c.example.edu",
        public_panel_origin="https://p.example.edu",
        provider_mode="real", gemini_api_key="test-key",
        llm_model_id="gemini-3-test-llm-001",
        embedding_model_id="test-embedding-001",
        **strong_secrets,
    )
    app = create_app(s)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/docs")).status_code == 404
        assert (await c.get("/openapi.json")).status_code == 404


def test_trailing_newline_request_id_is_not_accepted() -> None:
    from app.middleware import accept_request_id

    assert accept_request_id("abcdefgh\n") != "abcdefgh\n"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/admin/api", True),
        ("/admin/api/sessions", True),
        ("/admin/apiary", False),
        ("/admin/api-docs.json", False),
        ("/admin", False),
    ],
)
def test_path_prefixes_match_whole_segments(path: str, expected: bool) -> None:
    """Regression: a bare startswith gave /admin/apiary the no-store treatment."""
    from app.middleware import _under_any

    assert _under_any(path, ("/admin/api",)) is expected


def test_a_validation_problem_names_the_fields_but_never_values_or_invented_keys() -> None:
    # covers: API-003
    from app.errors import MAX_FIELDS, invalid_fields

    errors = [
        {"loc": ("body", "settings", "top_k"), "type": "less_than_equal", "input": 99},
        {"loc": ("body", "sample_questions", 2), "type": "string_too_long", "input": "x" * 300},
        {"loc": ("body", "settings", "top_k"), "type": "int_type", "input": "a"},  # once
        {"loc": ("body", "Evil Key<script>"), "type": "missing"},  # not an identifier: left out
        {"loc": ("body", "anything"), "type": "extra_forbidden", "input": 1},  # the caller's own key
        {"loc": ("query", "limit"), "type": "less_than_equal"},  # not the body
        {"loc": ("body",), "type": "missing"},
        "not a dict",
    ]
    assert invalid_fields(errors) == ["settings.top_k", "sample_questions.2"]
    many = [{"loc": ("body", f"f{n}"), "type": "missing"} for n in range(50)]
    assert len(invalid_fields(many)) == MAX_FIELDS
