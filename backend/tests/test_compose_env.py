# covers: ING-051, ARC-040
"""The app containers get every setting real providers need; a missing one would stop the
service at start (GEMINI_API_KEY) or silently drop the operator's value (rates)."""

from __future__ import annotations

from pathlib import Path

import yaml

from app.config import Settings

ROOT = Path(__file__).resolve().parents[2]
PROVIDER_SETTINGS = (
    "PROVIDER_MODE",
    "GEMINI_API_KEY",
    "LLM_MODEL_ID",
    "EMBEDDING_MODEL_ID",
    "EMBEDDING_REQUESTS_PER_MINUTE",
    "EMBEDDING_TOKENS_PER_MINUTE",
    "EMBEDDING_BATCH_TOKENS",
    "SEARCH_ARM_LIMIT",
    "SEARCH_FUSED_LIMIT",
    "SEARCH_RRF_K",
    "SEARCH_EF_SEARCH",
    "SEARCH_TYPO_SIMILARITY",
    "SEARCH_QUERY_EMBEDDINGS_PER_MINUTE",
    "SEARCH_EMBEDDING_TIMEOUT_MS",
)


def test_provider_settings_reach_the_app_containers() -> None:
    env = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["x-app-env"]
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in PROVIDER_SETTINGS:
        assert name.lower() in Settings.model_fields, name
        assert name in env, name
        assert f"${{{name}" in str(env[name]), name
        assert f"\n{name}=" in example, name
