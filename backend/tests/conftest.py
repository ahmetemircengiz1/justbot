"""Shared fixtures. Tests never import app.main at module level of unit tests (testing rule)."""

from __future__ import annotations

import os
import secrets
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from hypothesis import settings as hypothesis_settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

hypothesis_settings.register_profile("ci", max_examples=200, derandomize=True, deadline=None)
hypothesis_settings.register_profile("deep", max_examples=5000, deadline=None)
hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

SECRET_NAMES = ("session_secret", "key_pepper", "totp_encryption_key", "widget_token_secret", "health_deep_token")


def make_strong_secrets() -> dict[str, str]:
    """Fresh random hex secrets per test; never committed, never placeholder-like."""
    return {name: secrets.token_hex(32) for name in SECRET_NAMES}


@pytest.fixture
def strong_secrets() -> dict[str, str]:
    return make_strong_secrets()


@pytest.fixture
def settings(strong_secrets: dict[str, str]):
    from app.config import Environment, Settings

    return Settings(justbot_env=Environment.TEST, **strong_secrets)


@pytest.fixture
async def app(settings):
    from app.main import create_app

    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c
