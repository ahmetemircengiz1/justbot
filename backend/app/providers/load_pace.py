"""The paced fake LLM's timing (EVL-080), stdlib only: shared by the server's `LoadLLM` and the
load client (`loadtest/locustfile.py`), which subtracts the same LLM time from what it measured.
"""

from __future__ import annotations

import math
import random
import re

TTFT_MEDIAN_S = 0.6  # EVL-080: log-normal first token, median 600 ms
TTFT_SIGMA = 0.5
TOKENS_PER_S = 40.0  # EVL-080: 40 tokens a second
ANSWER_WORDS = 48
WORDS = ("Kaynakta", "belirtildiği", "üzere", "başvurular", "takvimde", "yazan", "tarihlerde", "yapılır")
MARKER = re.compile(r"\bltq([a-p]{8})\b")


def marker(n: int) -> str:
    """The question marker of request number `n` (0 <= n < 2**32)."""
    if not 0 <= n < 2**32:
        raise ValueError("request number out of range")
    return "ltq" + "".join(chr(ord("a") + int(d, 16)) for d in f"{n:08x}")


def number_of(text: str) -> int | None:
    found = MARKER.findall(text)  # the last one: the question asked now, after any earlier turns
    if not found:
        return None
    return int("".join(f"{ord(c) - ord('a'):x}" for c in found[-1]), 16)


def pace(n: int | None) -> tuple[float, int]:
    """(seconds to the first token, answer words) of request `n`; one word is one token here."""
    rng = random.Random(n) if n is not None else random.Random()
    ttft = rng.lognormvariate(math.log(TTFT_MEDIAN_S), TTFT_SIGMA)
    return min(ttft, 10.0), ANSWER_WORDS


def llm_seconds(n: int) -> float:
    """What the load client subtracts: the first token plus the streamed words."""
    ttft, words = pace(n)
    return ttft + (words - 1) / TOKENS_PER_S
