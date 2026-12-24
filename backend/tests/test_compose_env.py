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
    "SEARCH_QUERY_EMBEDDINGS_PER_BOT_PER_MINUTE",
    "SEARCH_EMBEDDING_TIMEOUT_MS",
    "RERANKER_URL",
    "RERANKER_SECRET",
    "RERANK_TIMEOUT_MS",
    "RERANK_TOP_K",
    "ANSWERABLE_RERANK_THRESHOLD",
    "ANSWERABLE_VECTOR_THRESHOLD",
    "LLM_TEMPERATURE",
    "LLM_MAX_OUTPUT_TOKENS",
    "LLM_MAX_OUTPUT_TOKENS_SHORT",
    "LLM_STREAM_TIMEOUT_SECONDS",
    "SEMANTIC_CACHE_THRESHOLD",
    "SEMANTIC_CACHE_TTL_DAYS",
    "CONDENSE_TIMEOUT_MS",
    "LLM_THINKING_LEVEL",
    "CONTENT_TIMEZONE",
)


def test_provider_settings_reach_the_app_containers() -> None:
    env = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["x-app-env"]
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in PROVIDER_SETTINGS:
        assert name.lower() in Settings.model_fields, name
        assert name in env, name
        assert f"${{{name}" in str(env[name]), name
        assert f"\n{name}=" in example, name


def test_the_reranker_is_isolated_and_optional() -> None:
    """RAG-040, SEC-110: its own internal network, hardened, its own non-root user, and only under
    the `rerank` profile. Its only peers are the api and the worker, whose publish gate asks
    through the chat's pipeline (decision record 2026-12-19-yayin-kapisi)."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    reranker = compose["services"]["reranker"]
    assert reranker["profiles"] == ["rerank"] and reranker["networks"] == ["rerank"]
    assert reranker["read_only"] is True and reranker["cap_drop"] == ["ALL"]
    assert "volumes" not in reranker and "ports" not in reranker
    assert compose["networks"]["rerank"] == {"internal": True}
    peers = {name for name, service in compose["services"].items() if "rerank" in service.get("networks", [])}
    assert peers == {"api", "worker", "reranker"}  # never the parser, which reads untrusted files
    dockerfile = (ROOT / "reranker" / "Dockerfile").read_text(encoding="utf-8")
    runtime = dockerfile[dockerfile.index("AS runtime"):]
    assert "USER 10003:10003" in runtime and "app.selfcheck" in runtime
    assert "--require-hashes" in dockerfile and "--no-deps" in dockerfile


def test_no_empty_example_value_is_followed_by_a_comment() -> None:
    """Compose reads `NAME=   # note` as the value "# note" (it broke RERANKER_URL in CI)."""
    import re

    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.findall(r"(?m)^[A-Z0-9_]+=[ \t]+#.*$", example) == []
