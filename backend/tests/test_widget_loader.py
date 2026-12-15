"""widget.js and its button theme (#98): served on the chat origin, pinned by SRI, theme only for
the widget's own sites (API-030, SEC-103)."""

# covers: API-030, API-032, SEC-103

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
from pathlib import Path

import pytest

from app.routers import widget_loader
from app.routers.widget_loader import STATIC, loader_files, readable_headers
from tests.test_hosted_page import on_chat
from tests.test_platform_invites import gate_open  # noqa: F401  (fixture)
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)
from tests.test_widget_sessions import EMBED, chat_origin, widget

LOADER = "/widget/v1/widget.js"
RELEASE = Path(__file__).resolve().parents[2] / "widget" / "loader-release.json"


def theme_path(widget_id: str) -> str:
    return f"/widget/v1/config/{widget_id}"


def from_site(panel_app, origin: str | None = EMBED) -> dict[str, str]:
    headers = on_chat(panel_app)
    if origin is not None:
        headers["origin"] = origin
    return headers


# --- the file ------------------------------------------------------------------------------------


def test_the_committed_loader_matches_its_manifest_and_budget() -> None:
    files = loader_files()
    manifest = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest) == set(files) and "v1" in files
    for version, (body, integrity) in files.items():
        assert manifest[version]["file"] == f"{version}/widget.js" and manifest[version]["integrity"] == integrity
        assert integrity == "sha384-" + base64.b64encode(hashlib.sha384(body).digest()).decode()
        assert len(gzip.compress(body)) < 10 * 1024  # API-030
        assert not re.search(rb"\.(innerHTML|outerHTML)\s*=[^=]|insertAdjacentHTML|document\.write\(|eval\(", body)


def test_a_released_version_never_changes_or_disappears() -> None:
    # Review round 5: every snippet pins its version's integrity, so a released file is frozen.
    release = json.loads(RELEASE.read_text(encoding="utf-8"))
    assert release["current"] in loader_files()
    for version, pinned in release["released"].items():
        assert loader_files()[version][1] == pinned, version
    manifest = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    for version, entry in manifest.items():
        assert entry["released"] is (release["released"].get(version) == entry["integrity"]), version


def test_production_refuses_an_unreleased_loader(tmp_path, monkeypatch) -> None:
    # Review round 10: the pin must not stay a promise; the first live deploy needs it.
    manifest = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    (tmp_path / "v1").mkdir()
    (tmp_path / "v1" / "widget.js").write_bytes((STATIC / "v1" / "widget.js").read_bytes())
    monkeypatch.setattr(widget_loader, "STATIC", tmp_path)
    try:
        for released, expected in ((False, ["v1"]), (True, [])):
            (tmp_path / "manifest.json").write_text(json.dumps({"v1": {**manifest["v1"], "released": released}}))
            loader_files.cache_clear()
            assert widget_loader.unreleased_versions() == expected
            if expected:
                with pytest.raises(RuntimeError, match="v1"):
                    widget_loader.require_released_loader()
            else:
                widget_loader.require_released_loader()
        (tmp_path / "manifest.json").write_text(json.dumps({"v1": {k: v for k, v in manifest["v1"].items() if k != "released"}}))
        loader_files.cache_clear()
        with pytest.raises(RuntimeError):
            loader_files()
    finally:
        loader_files.cache_clear()


def test_a_loader_that_differs_from_its_manifest_is_never_served(tmp_path, monkeypatch) -> None:
    good = (STATIC / "v1" / "widget.js").read_bytes()
    (tmp_path / "v1").mkdir()
    (tmp_path / "v1" / "widget.js").write_bytes(good + b"\n")
    (tmp_path / "manifest.json").write_bytes((STATIC / "manifest.json").read_bytes())
    monkeypatch.setattr(widget_loader, "STATIC", tmp_path)
    loader_files.cache_clear()
    try:
        with pytest.raises(RuntimeError):
            loader_files()
        (tmp_path / "v1" / "widget.js").write_bytes(good)
        loader_files.cache_clear()
        assert loader_files()["v1"][0] == good
        for bad in ('{"v1": {"file": "../x.js", "integrity": "sha384-x"}}', '{"../v1": {"file": "v1/widget.js"}}', "{}", "[]"):
            (tmp_path / "manifest.json").write_text(bad)
            loader_files.cache_clear()
            with pytest.raises(RuntimeError):
                loader_files()
    finally:
        loader_files.cache_clear()


@pytest.mark.db
async def test_the_loader_is_served_for_sri_from_any_site(panel_app, http) -> None:
    response = await http.get(LOADER, headers=from_site(panel_app, "https://anything.example"))
    assert response.status_code == 200
    body, _ = loader_files()["v1"]
    assert response.content == body
    assert response.headers["content-type"].startswith("text/javascript")
    # crossorigin="anonymous" + integrity: the file must be readable cross-origin, credential-free.
    assert response.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in response.headers
    assert response.headers["cross-origin-resource-policy"] == "cross-origin"
    assert response.headers["cache-control"] == "public, max-age=3600"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.db
async def test_the_loader_lives_on_the_chat_origin_alone(panel_app, http) -> None:
    for host in ("panel.test", "api.example.edu", chat_origin(panel_app).split("://", 1)[1] + ".evil.example", ""):
        assert (await http.get(LOADER, headers={"host": host})).status_code == 404, host
    for path in ("/widget/v1/manifest.json", "/widget/v99/widget.js", "/widget/v1/widget.min.js", "/widget/widget.js",
                 "/widget/..%2Fv1/widget.js", "/widget/manifest.json/widget.js", "/widget/V1/widget.js"):
        assert (await http.get(path, headers=on_chat(panel_app))).status_code == 404, path


# --- the theme -----------------------------------------------------------------------------------


@pytest.mark.db
async def test_the_theme_is_given_to_the_widgets_own_sites(panel_app, http, clock, superuser_conn) -> None:
    theme = {"primary_color": "#7A1F1F", "position": "left", "default_language": "en"}
    _, _, created = await widget(http, panel_app, clock, superuser_conn, theme=theme)
    response = await http.get(theme_path(created["widget"]["id"]), headers=from_site(panel_app))
    assert response.status_code == 200, response.text
    assert response.json() == {**theme, "on_primary": "#FFFFFF"}
    assert response.headers["access-control-allow-origin"] == EMBED
    assert "access-control-allow-credentials" not in response.headers
    assert response.headers["vary"] == "Origin"
    assert response.headers["cache-control"] == "private, max-age=300"


@pytest.mark.db
async def test_other_sites_and_no_origin_get_the_generic_404(panel_app, http, clock, superuser_conn) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    path = theme_path(created["widget"]["id"])
    for origin in (None, "null", "https://evil.example", EMBED + "/", EMBED.upper(), EMBED + ":443", chat_origin(panel_app)):
        response = await http.get(path, headers=from_site(panel_app, origin))
        assert response.status_code == 404, origin
        # Review round 13: the refusal is readable by a well-formed origin, so widget.js tells
        # "not here" from a failure the browser hides; it names no widget and holds no data.
        assert response.headers.get("access-control-allow-origin") == readable_headers(origin).get("Access-Control-Allow-Origin"), origin
    assert readable_headers("https://evil.example") == {"Access-Control-Allow-Origin": "https://evil.example", "Vary": "Origin"}


@pytest.mark.db
async def test_unknown_closed_or_foreign_hosted_widgets_are_a_404(panel_app, http, clock, superuser_conn) -> None:
    iid, _, created = await widget(http, panel_app, clock, superuser_conn)
    wid = created["widget"]["id"]
    for path in (theme_path("wdg_" + "Z" * 22), theme_path("nonsense"), theme_path(wid + "x")):
        response = await http.get(path, headers=from_site(panel_app))
        assert response.status_code == 404, path
        assert response.headers["access-control-allow-origin"] == EMBED  # readable: "no button here"
    assert (await http.get(theme_path(wid), headers={"host": "api.example.edu", "origin": EMBED})).status_code == 404
    await superuser_conn.execute("UPDATE institutions SET status = 'suspended' WHERE id = $1", iid)
    assert (await http.get(theme_path(wid), headers=from_site(panel_app))).status_code == 404
    await superuser_conn.execute("UPDATE institutions SET status = 'active' WHERE id = $1", iid)
    assert (await http.get(theme_path(wid), headers=from_site(panel_app))).status_code == 200
    await superuser_conn.execute("UPDATE widgets SET status = 'disabled' WHERE public_id = $1", wid)
    assert (await http.get(theme_path(wid), headers=from_site(panel_app))).status_code == 404


@pytest.mark.db
async def test_the_theme_is_ip_limited_and_says_so_readably(panel_app, http, clock, superuser_conn) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    settings = panel_app.state.settings
    assert settings.widget_theme_ip_limit_per_minute > settings.widget_config_ip_limit_per_minute  # every page view
    panel_app.state.settings = settings.model_copy(update={"widget_theme_ip_limit_per_minute": 2})
    path = theme_path(created["widget"]["id"])
    codes = [(await http.get(path, headers=from_site(panel_app))).status_code for _ in range(2)]
    assert codes == [200, 200]
    # Review round 5: widget.js must see "busy" (and draw the default button), so the 429 carries
    # the CORS header; it names no widget and holds no data.
    busy = await http.get(path, headers=from_site(panel_app, "https://other.example"))
    assert busy.status_code == 429
    assert busy.headers["access-control-allow-origin"] == "https://other.example"
    assert busy.headers["vary"] == "Origin"
    for origin in (None, "null", "https://x.co; evil"):
        response = await http.get(path, headers=from_site(panel_app, origin))
        assert response.status_code == 429 and "access-control-allow-origin" not in response.headers, origin
