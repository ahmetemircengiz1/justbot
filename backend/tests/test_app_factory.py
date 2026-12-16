# covers: ARC-041
"""Integration-style: builds the real app via create_app."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Environment, Settings, WeakSecretError


def test_create_app_refuses_weak_prod_settings() -> None:
    from app.main import create_app

    with pytest.raises((WeakSecretError, ValidationError)):
        create_app(
            Settings(
                justbot_env=Environment.PROD,
                public_api_origin="https://a.example.edu",
                public_chat_origin="https://c.example.edu",
                public_panel_origin="https://p.example.edu",
            )
        )


def test_create_app_refuses_an_unreleased_widget_loader_in_prod(monkeypatch) -> None:
    # #98 review round 10: a live snippet pins widget.js's integrity for good, so production
    # does not start while a served version can still change (widget/loader-release.json).
    from app.main import create_app
    from app.routers import widget_loader
    from tests.conftest import make_strong_secrets
    from tests.test_config import HTTPS

    monkeypatch.setattr(widget_loader, "unreleased_versions", lambda: ["v1"])
    with pytest.raises(RuntimeError, match="widget loader versions not released"):
        create_app(Settings(justbot_env=Environment.PROD, **HTTPS, **make_strong_secrets()))
    calls: list[str] = []
    monkeypatch.setattr(widget_loader, "require_released_loader", lambda: calls.append("checked"))
    for env in (Environment.STAGING, Environment.PROD):
        create_app(Settings(justbot_env=env, **HTTPS, **make_strong_secrets()))
    assert calls == ["checked"]  # production only


def test_create_app_refuses_a_broken_panel_build(monkeypatch, tmp_path) -> None:
    # #106 review round 5: a stale index.html naming a missing asset stops the boot, not the
    # first visit to /admin.
    from app.main import create_app
    from app.routers import panel_page
    from tests.conftest import make_strong_secrets
    from tests.test_config import HTTPS

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text('<script type="module" src="/admin/assets/gone.js"></script>', encoding="utf-8")
    monkeypatch.setattr(panel_page, "STATIC", tmp_path)
    panel_page.assets.cache_clear()
    panel_page.shell.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="panel build is incomplete"):
            create_app(Settings(justbot_env=Environment.STAGING, **HTTPS, **make_strong_secrets()))
    finally:
        panel_page.assets.cache_clear()
        panel_page.shell.cache_clear()
