from __future__ import annotations

import os
import shutil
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
HAS_TESSERACT = shutil.which("tesseract") is not None
if os.environ.get("PARSER_REQUIRE_OCR") == "1" and not HAS_TESSERACT:
    # CI: the OCR tests must run, never be skipped because the engine went missing from the image.
    raise RuntimeError("PARSER_REQUIRE_OCR=1 but tesseract is not installed")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_posix = pytest.mark.skip(reason="needs fork and rlimits: runs on Linux CI and in the sandbox image")
    skip_container = pytest.mark.skip(reason="set PARSER_CONTAINER_TESTS=1 to drive the real sandbox container")
    skip_ocr = pytest.mark.skip(reason="no Tesseract here: runs in the parser test image (docker build --target test parser)")
    for item in items:
        if "posix" in item.keywords and not POSIX:
            item.add_marker(skip_posix)
        if "container" in item.keywords and os.environ.get("PARSER_CONTAINER_TESTS") != "1":
            item.add_marker(skip_container)
        if "ocr" in item.keywords and not HAS_TESSERACT:
            item.add_marker(skip_ocr)


@pytest.fixture(autouse=True)
def _no_tesseract_reads_nothing(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Development machines without Tesseract (Windows): OCR reads nothing, as it would on a blank
    scan, so tests about the text layer still run. Tests marked `ocr` use the real engine and are
    skipped here; CI runs the whole suite in the parser test image, which has Tesseract."""
    if HAS_TESSERACT or "ocr" in request.keywords or "real_ocr_engine" in request.fixturenames:
        return
    from app import ocr

    monkeypatch.setattr(ocr, "ocr_image", lambda path, dpi, timeout=None: ocr.OcrPage(lines=[], confidence=None))


@pytest.fixture
def real_ocr_engine() -> None:
    """Opt out of the development shim (for tests of the engine's failure paths)."""
