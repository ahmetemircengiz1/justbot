"""Image build step: the runtime libraries must reproduce the conversion's int8 scores.

The conversion stage measured the int8 model with its own tokenizer and ONNX Runtime; the
runtime image ships other wheels. Recomputing the manifest's pairs here and comparing catches
any drift (a tokenizer that splits differently, a runtime that loads the graph differently)
before the image exists, and checks the shipped files against the manifest hashes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from pathlib import Path

from app.logging_setup import configure_logging
from app.scorer import OnnxScorer

logger = logging.getLogger("reranker")

TOLERANCE = 1e-3


def main(model_dir: str) -> None:
    root = Path(model_dir)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    for name, expected in manifest["files"].items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise SystemExit(f"hash mismatch for {name}")
    scorer = OnnxScorer(model_dir, threads=1, max_tokens=512)
    got = [scorer.score(q, [p])[0] for q, p in manifest["pairs"]]
    drift = max(abs(a - b) for a, b in zip(got, manifest["int8_scores"], strict=True))
    if drift > TOLERANCE:
        raise SystemExit(f"runtime scores drift from the conversion by {drift:.5f}")
    logger.info("reranker_selfcheck_ok drift=%.6f", drift)


if __name__ == "__main__":
    configure_logging()
    main(sys.argv[1] if len(sys.argv) > 1 else "/opt/model")
