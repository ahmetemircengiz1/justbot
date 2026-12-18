"""Evaluation: data sets, metrics, the runner and the regression gate (Spec 06).

The package imports the backend's text helpers (`app.*`): the backend root goes on the path,
so `python -m eval.golden` runs from the repository root as the tests do."""

import sys
from pathlib import Path

_BACKEND = str(Path(__file__).resolve().parents[1] / "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)
