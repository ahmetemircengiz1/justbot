"""The hosted chat page (#97): its per-widget CSP and its built assets (SEC-100, API-040)."""

# covers: SEC-100, SEC-101, API-040

from __future__ import annotations

import gzip
import re

import pytest

from app.routers.hosted_page import STATIC, content_security_policy, host_matches, manifest
from tests.test_platform_invites import gate_open  # noqa: F401  (fixture)
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)
from tests.test_widget_sessions import EMBED, chat_origin, widget

pytestmark = pytest.mark.db


def on_chat(panel_app) -> dict[str, str]:
    """The Host of a request made to the chat origin."""
    return {"host": chat_origin(panel_app).split("://", 1)[1]}


def directives(csp: str) -> dict[str, str]:
    return {part.split(" ", 1)[0]: part.split(" ", 1)[1] if " " in part else "" for part in csp.split("; ")}


async def test_the_page_may_be_framed_only_by_the_widgets_sites(panel_app, http, clock, superuser_conn) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    response = await http.get(f"/w/{created['widget']['id']}", headers=on_chat(panel_app))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    csp = directives(response.headers["content-security-policy"])
    api = panel_app.state.settings.public_api_origin
    assert csp["frame-ancestors"] == EMBED
    assert csp["default-src"] == "'none'" and csp["base-uri"] == "'none'" and csp["form-action"] == "'none'"
    assert csp["script-src"] == "'self' https://challenges.cloudflare.com"
    assert csp["style-src"] == "'self'" and csp["connect-src"] == api
    assert csp["frame-src"] == "https://challenges.cloudflare.com"
    assert "x-frame-options" not in response.headers  # frame-ancestors decides
    assert response.headers["x-content-type-options"] == "nosniff"
    body = response.text
    assert f'<meta name="justbot-api" content="{api}">' in body
    assert "<script>" not in body and "style=" not in body  # no inline script or style
    files = manifest()
    assert f'/w/assets/{files["js"]}' in body and f'/w/assets/{files["css"]}' in body


async def test_a_widget_with_no_sites_is_framed_nowhere(panel_app, http, clock, superuser_conn) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn, allowed_origins=[], direct_access=True)
    response = await http.get(f"/w/{created['widget']['id']}", headers=on_chat(panel_app))
    assert directives(response.headers["content-security-policy"])["frame-ancestors"] == "'none'"


async def test_a_stored_origin_cannot_add_a_directive(panel_app, http, clock, superuser_conn) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    await superuser_conn.execute(
        "UPDATE widgets SET allowed_origins = $2 WHERE public_id = $1",
        created["widget"]["id"], [EMBED, "https://x.co; script-src *", "https://ok.edu.tr"],
    )
    csp = (await http.get(f"/w/{created['widget']['id']}", headers=on_chat(panel_app))).headers["content-security-policy"]
    assert directives(csp)["frame-ancestors"] == f"{EMBED} https://ok.edu.tr"
    assert csp.count("script-src") == 1


async def test_unknown_or_closed_widgets_are_a_404(panel_app, http, clock, superuser_conn) -> None:
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    for path in ("/w/wdg_" + "Z" * 22, "/w/nonsense", "/w/" + created["widget"]["id"] + "x"):
        response = await http.get(path, headers=on_chat(panel_app))
        assert response.status_code == 404, path
    await superuser_conn.execute("UPDATE widgets SET status = 'disabled' WHERE public_id = $1", created["widget"]["id"])
    assert (await http.get(f"/w/{created['widget']['id']}", headers=on_chat(panel_app))).status_code == 404


async def test_a_suspended_institutions_page_is_a_404(panel_app, http, clock, superuser_conn) -> None:
    iid, _, created = await widget(http, panel_app, clock, superuser_conn)
    page = f"/w/{created['widget']['id']}"
    assert (await http.get(page, headers=on_chat(panel_app))).status_code == 200
    await superuser_conn.execute("UPDATE institutions SET status = 'suspended' WHERE id = $1", iid)
    assert (await http.get(page, headers=on_chat(panel_app))).status_code == 404


async def test_the_page_lives_on_the_chat_origin_alone(panel_app, http, clock, superuser_conn) -> None:
    # On the API or panel host it would run Turnstile and answers beside the panel's session.
    _, _, created = await widget(http, panel_app, clock, superuser_conn)
    files = manifest()
    for host in ("panel.test", "api.example.edu", chat_origin(panel_app).split("://", 1)[1] + ".evil.example", ""):
        for path in (f"/w/{created['widget']['id']}", f"/w/assets/{files['js']}"):
            response = await http.get(path, headers={"host": host})
            assert response.status_code == 404, (host, path)
            assert response.headers["x-frame-options"] == "DENY"  # nothing framable off the chat origin
    assert (await http.get(f"/w/{created['widget']['id']}", headers=on_chat(panel_app))).status_code == 200


async def test_other_pages_still_refuse_every_frame(http) -> None:
    response = await http.get("/health")
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


async def test_the_built_assets_are_served_for_good_and_nothing_else(panel_app, http) -> None:
    files = manifest()
    js = await http.get(f"/w/assets/{files['js']}", headers=on_chat(panel_app))
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert js.headers["cache-control"] == "public, max-age=31536000, immutable"
    css = await http.get(f"/w/assets/{files['css']}", headers=on_chat(panel_app))
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    for name in ("manifest.json", "app.0000000000000000.js", "..%2Fmain.py", "app.js"):
        assert (await http.get(f"/w/assets/{name}", headers=on_chat(panel_app))).status_code == 404, name


def test_the_build_fits_its_budget_and_holds_no_raw_html_sink() -> None:
    files = manifest()
    js = (STATIC / files["js"]).read_bytes()
    css = (STATIC / files["css"]).read_bytes()
    assert len(gzip.compress(js + css)) < 60 * 1024  # API-040
    assert not re.search(rb"\.(innerHTML|outerHTML)\s*=[^=]|insertAdjacentHTML|document\.write\(", js)


def test_the_chat_host_is_recognised_however_it_is_written() -> None:
    for host in ("chat.uni.edu", "CHAT.uni.edu", "chat.uni.edu.", "chat.uni.edu:443", "chat.uni.edu.:443", " chat.uni.edu "):
        assert host_matches(host, "https://chat.uni.edu"), host
    for host in ("chat.uni.edu:8443", "api.uni.edu", "chat.uni.edu.evil", "api:8000", "", ":443", "chat.uni.edu:80"):
        assert not host_matches(host, "https://chat.uni.edu"), host
    assert host_matches("localhost:8081", "http://localhost:8081") and host_matches("chat.test:80", "http://chat.test")
    assert not host_matches("localhost:8080", "http://localhost:8081")


def test_the_policy_names_well_formed_origins_only() -> None:
    csp = content_security_policy("https://api.x.edu.tr", ["https://a.edu.tr", "javascript:alert(1)", "https://b.edu.tr:8443", ""])
    assert directives(csp)["frame-ancestors"] == "https://a.edu.tr https://b.edu.tr:8443"
