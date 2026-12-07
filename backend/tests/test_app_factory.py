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
