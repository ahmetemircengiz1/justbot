"""Alias of `app.services.evaluation.detectors`: the scoring moved to the backend so the publish gate
(Spec 06 section 7) can use it inside the backend image. `eval.detectors` is the same module object,
so names, private helpers and monkeypatching all reach the one implementation."""

import sys

from app.services.evaluation import detectors as _module

sys.modules[__name__] = _module
