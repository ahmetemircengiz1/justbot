"""The admin panel's page (#106): its static shell, CSP, assets and Host (SEC-100, SEC-101)."""

# covers: SEC-100, SEC-101, API-060

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from app.routers import panel_page
from app.routers.panel_page import CONTENT_SECURITY_POLICY, STATIC, assets, shell
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    PANEL_ORIGIN,
    clock,
    http,
    panel_app,
)

ON_PANEL = {"host": PANEL_ORIGIN.split("://", 1)[1]}
# The JS bundle's gzip budget: a sign-in screen must load fast on a campus connection.
JS_BUDGET_GZIP = 200 * 1024


def directives(csp: str) -> dict[str, str]:
    return {part.split(" ", 1)[0]: part.split(" ", 1)[1] if " " in part else "" for part in csp.split("; ")}


def test_the_committed_build_is_whole_and_within_budget() -> None:
    page = shell()
    names = assets()
    assert any(n.endswith(".js") for n in names) and any(n.endswith(".css") for n in names)
    for name in names:
        assert f"/admin/assets/{name}" in page, name  # nothing stale is served
        if name.endswith(".js"):
            assert len(gzip.compress((STATIC / "assets" / name).read_bytes())) <= JS_BUDGET_GZIP


def test_policy_allows_only_the_panels_own_origin() -> None:
    csp = directives(CONTENT_SECURITY_POLICY)
    assert csp["default-src"] == "'none'" and csp["frame-ancestors"] == "'none'" and csp["base-uri"] == "'none'"
    assert csp["script-src"] == "'self'" and csp["style-src"] == "'self'" and csp["connect-src"] == "'self'"
    assert "unsafe" not in CONTENT_SECURITY_POLICY


@pytest.mark.parametrize(
    "index",
    [
        '<script type="module" src="/admin/assets/a.js"></script><script>alert(1)</script>',
        '<script type="module" src="/admin/assets/missing.js"></script>',
        "<p>no assets</p>",
    ],
)
def test_a_broken_or_inlined_build_is_refused(tmp_path: Path, monkeypatch, index: str) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.js").write_text("x", encoding="utf-8")
    (tmp_path / "index.html").write_text(index, encoding="utf-8")
    monkeypatch.setattr(panel_page, "STATIC", tmp_path)
    assets.cache_clear()
    shell.cache_clear()
    try:
        with pytest.raises(RuntimeError):
            shell()
    finally:
        assets.cache_clear()
        shell.cache_clear()


@pytest.mark.db
async def test_every_panel_address_gets_the_shell_with_its_policy(panel_app, http) -> None:
    for path in ("/admin", "/admin/", "/admin/account/sessions", "/admin/i/inst_" + "A" * 22, "/admin/anything/else"):
        response = await http.get(path, headers=ON_PANEL)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["cache-control"] == "no-cache"
        assert response.text == shell()


@pytest.mark.db
async def test_assets_are_served_immutable_and_nothing_else_is(panel_app, http) -> None:
    name = sorted(assets())[0]
    response = await http.get(f"/admin/assets/{name}", headers=ON_PANEL)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.content == (STATIC / "assets" / name).read_bytes()
    for bad in ("/admin/assets/nope.js", "/admin/assets/..%2Findex.html", "/admin/assets/" + name + ".map"):
        assert (await http.get(bad, headers=ON_PANEL)).status_code == 404, bad


@pytest.mark.db
async def test_api_paths_never_fall_back_to_the_page(panel_app, http) -> None:
    for path in ("/admin/api", "/admin/api/nonexistent", "/admin/api/institutions/x/y/z", "/admin/assets"):
        response = await http.get(path, headers=ON_PANEL)
        assert response.status_code in (401, 404), path
        assert not response.headers["content-type"].startswith("text/html"), path


@pytest.mark.db
async def test_other_hosts_get_a_404(panel_app, http) -> None:
    settings = panel_app.state.settings
    for origin in (settings.public_api_origin, settings.public_chat_origin, "https://evil.example"):
        host = {"host": origin.split("://", 1)[1]}
        assert (await http.get("/admin/", headers=host)).status_code == 404, origin
        assert (await http.get("/admin/assets/" + sorted(assets())[0], headers=host)).status_code == 404, origin


@pytest.mark.db
async def test_unknown_paths_are_a_404_for_every_method_and_host(panel_app, http) -> None:
    # Review round 1: the GET-only page route made unknown POSTs under /admin a 405 on every host.
    settings = panel_app.state.settings
    hosts = [ON_PANEL] + [{"host": o.split("://", 1)[1]} for o in (settings.public_api_origin, settings.public_chat_origin)]
    for host in hosts:
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):  # HEAD/OPTIONS: review round 2
            for path in ("/admin", "/admin/api/does-not-exist", "/admin/foo", "/admin/assets/x.js", "/admin/api/institutions/x/nonexistent"):
                response = await http.request(method, path, headers=host)
                assert response.status_code == 404, (method, path, host)


@pytest.mark.db
async def test_the_api_keeps_its_own_method_and_slash_answers(panel_app, http) -> None:
    # Review round 3: the page routes matched /admin/api/... fully, so a wrong method on a real
    # API route became a 404 (not 405) and trailing-slash redirects stopped.
    wrong_method = await http.post("/admin/api/sessions", headers=ON_PANEL)
    assert wrong_method.status_code == 405
    slash = await http.get("/admin/api/sessions/", headers=ON_PANEL)
    assert slash.status_code == 307 and slash.headers["location"].endswith("/admin/api/sessions")


@pytest.mark.db
async def test_a_long_path_is_no_different(panel_app, http) -> None:
    # Review round 4: a length limit answered 422 before the host check.
    api_host = {"host": panel_app.state.settings.public_api_origin.split("://", 1)[1]}
    long = "x" * 300
    for method in ("GET", "POST"):
        assert (await http.request(method, f"/admin/{long}", headers=api_host)).status_code == 404
        assert (await http.request(method, f"/admin/assets/{long}.js", headers=api_host)).status_code == 404
    assert (await http.get(f"/admin/{long}", headers=ON_PANEL)).status_code == 200  # the panel's own not-found screen
    assert (await http.get(f"/admin/assets/{long}.js", headers=ON_PANEL)).status_code == 404
