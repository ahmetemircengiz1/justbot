"""Cross-encoder scoring with ONNX Runtime (CPU, int8).

The model is `BAAI/bge-reranker-v2-m3` converted and quantized at image build time (see
`convert.py`); the image holds `model_int8.onnx` and `tokenizer.json` only. A score is the
sigmoid of the logit, 0..1, higher is more relevant.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from typing import Protocol


class Scorer(Protocol):
    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


def sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


class OnnxScorer:
    def __init__(self, model_dir: str, *, threads: int, max_tokens: int) -> None:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._np = np
        self._tokenizer = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=max_tokens, strategy="longest_first")
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            os.path.join(model_dir, "model_int8.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """One pair per model run, no padding. Dynamic int8 quantizes activations with one scale per
        tensor, so in a batch a pair's score would depend on its batch-mates (and on padding); one
        at a time, the same pair always gets the same score, as at conversion and self-check."""
        return [self._one(query, passage) for passage in passages]

    def _one(self, query: str, passage: str) -> float:
        np = self._np
        encoding = self._tokenizer.encode(query, passage)
        feed = {
            "input_ids": np.array([encoding.ids], dtype=np.int64),
            "attention_mask": np.array([encoding.attention_mask], dtype=np.int64),
        }
        if "token_type_ids" in self._inputs:
            feed["token_type_ids"] = np.array([encoding.type_ids], dtype=np.int64)
        (logits,) = self._session.run(None, feed)
        return sigmoid(float(logits[0][0]))
