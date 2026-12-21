"""The question classifier and the routing policy file (Spec 03 section 9, RAG-080..083).

The classifier is a multinomial logistic regression on the question's embedding: no LLM, a few
thousand multiplications. Its weights are a versioned file that `eval/train_classifier.py` writes
from the dev part of the golden set; it names the embedding model it was trained on and is used
with no other (ING-052). Attacks (i6) are the input guard's to name, never this classifier's.

Both files are named by settings, never by a path, and are checked when read: a broken file stops
the boot, while no classifier (none set, not there, another model's) means no class and the safe
pipeline j2 for every question (RAG-082).
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from operator import mul
from pathlib import Path
from typing import Any

from app.services.rag.resilience import MIN_CONFIDENCE, RoutingPolicy

logger = logging.getLogger(__name__)

POLICY_DIR = Path(__file__).resolve().parent / "policies"
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
LEARNED_CLASSES = ("i1", "i2", "i3", "i4", "i5")
_PIPELINES = frozenset({"j1", "j2", "j3", "j5"})


class RoutingFileError(ValueError):
    """A policy or classifier file that cannot be used as written."""


@dataclass(frozen=True)
class Prediction:
    query_class: str
    confidence: float


@dataclass(frozen=True)
class QuestionClassifier:
    version: str
    model: str  # the embedding model's label
    classes: tuple[str, ...]
    weights: tuple[tuple[float, ...], ...]  # one row per class
    bias: tuple[float, ...]

    def __post_init__(self) -> None:
        rows = {len(row) for row in self.weights}
        if not _NAME.fullmatch(self.version) or not self.model:
            raise RoutingFileError("a classifier needs a version and the embedding model's label")
        if len(self.classes) < 2 or len(set(self.classes)) != len(self.classes) or not set(self.classes) <= set(LEARNED_CLASSES):
            raise RoutingFileError(f"classes must be at least two different ones of {', '.join(LEARNED_CLASSES)}")
        if len(self.weights) != len(self.classes) or len(self.bias) != len(self.classes) or len(rows) != 1 or rows == {0}:
            raise RoutingFileError("one weight row of the same length and one bias per class")
        if not all(math.isfinite(v) for row in (*self.weights, self.bias) for v in row):
            raise RoutingFileError("weights must be finite numbers")

    def predict(self, vector: Sequence[float]) -> Prediction | None:
        """The likeliest class and its probability; None for a vector it cannot read."""
        if len(vector) != len(self.weights[0]):
            return None
        logits = [sum(map(mul, row, vector)) + b for row, b in zip(self.weights, self.bias, strict=True)]
        if not all(math.isfinite(v) for v in logits):
            return None
        shares = softmax(logits)
        best = max(range(len(shares)), key=shares.__getitem__)
        return Prediction(self.classes[best], shares[best])

    def to_json(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "model": self.model,
            "classes": list(self.classes),
            "weights": [list(row) for row in self.weights],
            "bias": list(self.bias),
        }


def softmax(logits: Sequence[float]) -> list[float]:
    top = max(logits)
    powers = [math.exp(v - top) for v in logits]
    total = math.fsum(powers)
    return [p / total for p in powers]


def _path(kind: str, name: str, directory: Path) -> Path:
    if not _NAME.fullmatch(name):
        raise RoutingFileError(f"{kind}: the name takes lower case letters, digits and dashes")
    return directory / f"{kind}.{name}.json"


def _read(path: Path) -> dict[str, Any]:
    def refuse(constant: str) -> float:
        raise ValueError(constant)

    try:
        data = json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse)
    except (OSError, ValueError, RecursionError) as error:
        raise RoutingFileError(f"{path.name}: cannot be read ({type(error).__name__})") from None
    if not isinstance(data, dict):
        raise RoutingFileError(f"{path.name}: an object is expected")
    return data


def load_policy(name: str, directory: Path = POLICY_DIR) -> RoutingPolicy:
    path = _path("routing_policy", name, directory)
    data = _read(path)
    table = data.get("table")
    if data.get("version") != name:
        raise RoutingFileError(f"{path.name}: its version is not its name")
    if not isinstance(table, dict) or set(table) != {*LEARNED_CLASSES, "i6"}:
        raise RoutingFileError(f"{path.name}: the table names each class once")
    if not all(isinstance(j, str) and j in _PIPELINES for j in table.values()):
        raise RoutingFileError(f"{path.name}: a class goes to one of {', '.join(sorted(_PIPELINES))}")
    if table["i6"] != "j5":  # SEC-011: no policy answers an attack
        raise RoutingFileError(f"{path.name}: i6 is always refused (j5)")
    return RoutingPolicy(version=name, table=dict(table), bands=_bands(path, data.get("bands", {}), table))


def _bands(path: Path, raw: object, table: dict[str, str]) -> dict[str, tuple[tuple[float | None, str], ...]]:
    """A class split by the classifier's confidence (EVL-070): rising thresholds in (0.5, 1], the
    last band open, every pipeline a known one, and the class's table entry the open band's."""
    if not isinstance(raw, dict):
        raise RoutingFileError(f"{path.name}: bands is an object")
    found: dict[str, tuple[tuple[float | None, str], ...]] = {}
    for query_class, rows in raw.items():
        if query_class not in LEARNED_CLASSES or not isinstance(rows, list) or not 2 <= len(rows) <= len(_PIPELINES):
            raise RoutingFileError(f"{path.name}: bands split a learned class into 2 to 4 pipelines")
        bands: list[tuple[float | None, str]] = []
        last = MIN_CONFIDENCE
        for n, row in enumerate(rows):
            open_band = n == len(rows) - 1
            if not isinstance(row, dict) or set(row) != ({"pipeline"} if open_band else {"below", "pipeline"}):
                raise RoutingFileError(f"{path.name}: a band names its pipeline and, but for the last, its bound")
            pipeline, below = row["pipeline"], row.get("below")
            if not isinstance(pipeline, str) or pipeline not in _PIPELINES:
                raise RoutingFileError(f"{path.name}: a band goes to one of {', '.join(sorted(_PIPELINES))}")
            if not open_band:
                if isinstance(below, bool) or not isinstance(below, (int, float)) or not last < below <= 1:
                    raise RoutingFileError(f"{path.name}: band bounds rise within (0.5, 1]")
                last = float(below)
            bands.append((None if open_band else float(below), pipeline))
        if bands[-1][1] != table[query_class]:
            raise RoutingFileError(f"{path.name}: the table names the open band's pipeline")
        found[query_class] = tuple(bands)
    return found


def parse_classifier(data: dict[str, Any]) -> QuestionClassifier:
    def numbers(values: object) -> tuple[float, ...]:
        if not isinstance(values, list) or not all(isinstance(v, int | float) and not isinstance(v, bool) for v in values):
            raise RoutingFileError("weights and bias are lists of numbers")
        try:
            return tuple(float(v) for v in values)
        except OverflowError:
            raise RoutingFileError("weights must be finite numbers") from None

    version, model, classes, weights = (data.get(k) for k in ("version", "model", "classes", "weights"))
    if not isinstance(version, str) or not isinstance(model, str) or not isinstance(weights, list):
        raise RoutingFileError("version, model and weights are required")
    if not isinstance(classes, list) or not all(isinstance(c, str) for c in classes):
        raise RoutingFileError("classes is a list of names")
    return QuestionClassifier(version, model, tuple(classes), tuple(numbers(r) for r in weights), numbers(data.get("bias")))


def load_classifier(name: str, label: str | None, directory: Path = POLICY_DIR) -> QuestionClassifier | None:
    """The classifier `name` for embeddings of the model `label`; None when there is none to use."""
    if not name:
        return None
    path = _path("question_classifier", name, directory)
    if not path.exists():
        logger.error("question_classifier_missing name=%s", name)
        return None
    found = parse_classifier(_read(path))
    if found.version != name:
        raise RoutingFileError(f"{path.name}: its version is not its name")
    if found.model != label:
        logger.error("question_classifier_model_mismatch name=%s model=%s", name, found.model)
        return None
    return found
