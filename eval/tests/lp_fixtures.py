"""A routing model small enough to solve by hand (shared by the LP tests)."""

from __future__ import annotations

import copy
from typing import Any

CLASSES = ("i1", "i2", "i3", "i4", "i5", "i6")


def _filler(value: Any, rest: Any) -> dict[str, Any]:
    return {i: (value if i == "i1" else rest) for i in CLASSES}


def tiny() -> dict[str, Any]:
    """Only i1 has demand (100). j1 costs 1 at quality 0.8, j2 costs 3 at quality 1.0, j3 is not
    offered and a person (j5) costs 100. At epsilon 0.9 the answer is half j1, half j2: cost 200,
    and each further quality point costs 10 (0.05 of the 100 questions move to j2 at +2 each)."""
    refuse_only = {"j1": None, "j2": None, "j3": None}
    return copy.deepcopy({
        "epsilon": 0.9,
        "attack_max": 0.02,
        "demand": _filler(100, 0),
        "peak": _filler(1, 0),
        "cache_hit": _filler(0.0, 0.0),
        "cost": _filler({"j1": 1.0, "j2": 3.0, "j3": None}, refuse_only),
        "penalty": _filler(100.0, 0.0),
        "quality": _filler({"j1": 0.8, "j2": 1.0, "j3": None, "j5": 1.0}, {"j1": None, "j2": None, "j3": None, "j5": 1.0}),
        "quality_min": _filler(0.0, 0.0),
        "latency": _filler({"j1": 1.0, "j2": 2.0, "j3": None, "j5": 0.3}, {"j1": None, "j2": None, "j3": None, "j5": 0.3}),
        "latency_max": _filler(5.0, 5.0),
        "attack": _filler({"j1": 0.0, "j2": 0.0, "j3": None, "j5": 0.0}, {"j1": None, "j2": None, "j3": None, "j5": 0.0}),
        "capacity": {"j1": 100, "j2": 100, "j3": 100},
    })
