from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from hypothesis import settings as hypothesis_settings

RERANKER_ROOT = Path(__file__).resolve().parents[1]
# The service package is `app`, like the backend's; this suite always runs in its own process.
sys.path.insert(0, str(RERANKER_ROOT))

hypothesis_settings.register_profile("ci", max_examples=200, derandomize=True, deadline=None)
hypothesis_settings.register_profile("deep", max_examples=5000, deadline=None)
hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

MODEL_DIR = os.environ.get("RERANKER_MODEL_DIR", "/opt/model")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    has_model = os.path.exists(os.path.join(MODEL_DIR, "model_int8.onnx"))
    skip = pytest.mark.skip(reason="no converted model here (RERANKER_MODEL_DIR)")
    for item in items:
        if "model" in item.keywords and not has_model:
            item.add_marker(skip)
