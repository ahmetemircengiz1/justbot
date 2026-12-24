"""Evaluation scoring shared by the offline runner (`eval/`) and the publish gate (Spec 06).

The scoring lives in the backend because the publish gate runs in the backend image, which does
not hold the `eval/` package; `eval.metrics` and `eval.detectors` are aliases of these modules.
"""
