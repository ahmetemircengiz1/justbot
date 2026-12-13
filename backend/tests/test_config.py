# covers: ARC-040, ARC-041

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Environment, Settings, WeakSecretError, secret_problem
from tests.conftest import make_strong_secrets

HTTPS = {
    "public_api_origin": "https://api.example.edu",
    "public_chat_origin": "https://chat.example.edu",
    "public_panel_origin": "https://panel.example.edu",
    "provider_mode": "real",
    "llm_model_id": "gemini-3-test-llm-001",
    "embedding_model_id": "test-embedding-001",
    "gemini_api_key": "test-key",
}


def test_local_allows_empty_secrets() -> None:
    assert Settings(justbot_env=Environment.LOCAL).justbot_env is Environment.LOCAL


@pytest.mark.parametrize("env", [Environment.STAGING, Environment.PROD])
def test_non_local_refuses_missing_secrets(env: Environment) -> None:
    with pytest.raises((WeakSecretError, ValidationError)):
        Settings(justbot_env=env, **HTTPS)


@pytest.mark.parametrize("weak", ["change-me", "short", "a" * 64, "my-secret-" + "x1y2" * 10])
def test_prod_refuses_weak_or_placeholder_secret(weak: str) -> None:
    values = make_strong_secrets()
    values["session_secret"] = weak
    with pytest.raises((WeakSecretError, ValidationError), match="SESSION_SECRET"):
        Settings(justbot_env=Environment.PROD, **HTTPS, **values)


def test_prod_refuses_reused_secret() -> None:
    values = make_strong_secrets()
    values["key_pepper"] = values["session_secret"]
    with pytest.raises((WeakSecretError, ValidationError), match="different"):
        Settings(justbot_env=Environment.PROD, **HTTPS, **values)


def test_prod_requires_https_origins() -> None:
    with pytest.raises((WeakSecretError, ValidationError), match="https"):
        Settings(justbot_env=Environment.PROD, **make_strong_secrets())


def test_prod_accepts_strong_config() -> None:
    s = Settings(justbot_env=Environment.PROD, **HTTPS, **make_strong_secrets())
    assert s.is_production and not s.expose_api_docs


def test_missing_environment_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JUSTBOT_ENV", raising=False)
    with pytest.raises(ValidationError):
        Settings()


def test_unknown_log_level_is_a_settings_error() -> None:
    with pytest.raises(ValidationError):
        Settings(justbot_env=Environment.LOCAL, log_level="VERBOSE")


def test_secret_problem_examples() -> None:
    assert secret_problem("0123456789abcdef" * 4) is None
    assert secret_problem("change-me") is not None


def test_admin_settings_require_only_named_passwords(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import DatabaseAdminSettings

    _isolate_from_env(monkeypatch)

    strong = make_strong_secrets()["session_secret"]
    owner_only = DatabaseAdminSettings(justbot_env=Environment.PROD, postgres_owner_password=strong)
    assert owner_only.require("postgres_owner_password") is owner_only
    with pytest.raises(WeakSecretError, match="POSTGRES_APP_PASSWORD"):
        owner_only.require("postgres_owner_password", "postgres_app_password")


def test_admin_settings_local_still_needs_presence(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import DatabaseAdminSettings

    _isolate_from_env(monkeypatch)

    with pytest.raises(WeakSecretError, match="missing"):
        DatabaseAdminSettings(justbot_env=Environment.LOCAL).require("postgres_maint_password")


def _isolate_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI exports real throwaway database passwords; these unit tests must not see them."""
    import os

    for key in list(os.environ):
        if key.upper().startswith("POSTGRES_") or key.upper() == "JUSTBOT_ENV":
            monkeypatch.delenv(key)


def test_fake_providers_refused_outside_local() -> None:
    values = {**HTTPS, "provider_mode": "fake"}
    with pytest.raises(ValidationError, match="only allowed in local/test"):
        Settings(justbot_env=Environment.STAGING, **values, **make_strong_secrets())


@pytest.mark.parametrize("alias", ["gemini-flash-latest", "LATEST", "", "default", " padded-001"])
def test_model_aliases_refused(alias: str) -> None:
    with pytest.raises(ValidationError):
        Settings(justbot_env=Environment.PROD, **{**HTTPS, "llm_model_id": alias}, **make_strong_secrets())


def test_upload_cap_may_not_exceed_what_the_parser_sandbox_accepts() -> None:
    """ARC-010/ING-012: a file the sandbox would refuse must not be accepted as an upload."""
    mib = 1024 * 1024
    assert Settings(justbot_env=Environment.LOCAL).upload_max_file_bytes <= Settings(justbot_env=Environment.LOCAL).parser_max_input_bytes
    Settings(justbot_env=Environment.LOCAL, upload_max_file_bytes=30 * mib, parser_max_input_bytes=30 * mib)
    with pytest.raises(ValidationError, match="PARSER_MAX_INPUT_BYTES"):
        Settings(justbot_env=Environment.LOCAL, upload_max_file_bytes=30 * mib, parser_max_input_bytes=25 * mib)


def test_real_providers_need_the_gemini_key() -> None:
    values = {**HTTPS, "gemini_api_key": ""}
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        Settings(justbot_env=Environment.LOCAL, **values)
