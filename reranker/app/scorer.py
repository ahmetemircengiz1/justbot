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
        self._tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            os.path.join(model_dir, "model_int8.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        np = self._np
        encodings = self._tokenizer.encode_batch([(query, p) for p in passages])
        feed = {
            "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
        }
        if "token_type_ids" in self._inputs:
            feed["token_type_ids"] = np.array([e.type_ids for e in encodings], dtype=np.int64)
        (logits,) = self._session.run(None, feed)
        return [sigmoid(float(row[0])) for row in logits]
