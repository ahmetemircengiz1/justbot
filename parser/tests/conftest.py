from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from hypothesis import settings as hypothesis_settings

PARSER_ROOT = Path(__file__).resolve().parents[1]
# The sandbox package is `app`, like the backend's; this suite always runs in its own process.
sys.path.insert(0, str(PARSER_ROOT))

hypothesis_settings.register_profile("ci", max_examples=200, derandomize=True, deadline=None)
hypothesis_settings.register_profile("deep", max_examples=5000, deadline=None)
hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

POSIX = os.name == "posix"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_posix = pytest.mark.skip(reason="needs fork and rlimits: runs on Linux CI and in the sandbox image")
    skip_container = pytest.mark.skip(reason="set PARSER_CONTAINER_TESTS=1 to drive the real sandbox container")
    for item in items:
        if "posix" in item.keywords and not POSIX:
            item.add_marker(skip_posix)
        if "container" in item.keywords and os.environ.get("PARSER_CONTAINER_TESTS") != "1":
            item.add_marker(skip_container)
