"""Build-time only: official BAAI/bge-reranker-v2-m3 -> ONNX -> dynamic int8 (Spec 01 section 2).

Supply chain (SEC-111): the weights come from the model's own repository at a pinned commit,
and every large file is checked against its pinned sha256 before use; no third-party export is
trusted. The int8 model is then checked against the fp32 model on Turkish and English pairs:
the ranking must hold and the scores stay close, or the build fails. `manifest.json` records
the source revision, the output hashes and the measured differences.

Runs in the `convert` stage of reranker/Dockerfile; nothing of it reaches the runtime image.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

REPO = "BAAI/bge-reranker-v2-m3"
REVISION = "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"
PINNED = {
    "model.safetensors": "d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286",
    "tokenizer.json": "69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15",
    "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
}
SMALL = ("config.json", "tokenizer_config.json", "special_tokens_map.json")  # pinned by the revision
MAX_SCORE_DIFF = 0.05
PAIRS = [
    ("Bütünleme sınavına kimler girebilir?", "Bütünleme sınavına, dönem sonu sınavında başarısız olan öğrenciler girebilir."),
    ("Bütünleme sınavına kimler girebilir?", "Yurt başvuruları güz yarıyılı öncesinde çevrim içi yapılır."),
    ("Staj defteri ne zaman teslim edilir?", "Zorunlu staj defteri stajın bitiminden sonraki iki hafta içinde teslim edilir."),
    ("Staj defteri ne zaman teslim edilir?", "Kayıt dondurma talebi dekanlığa dilekçe ile yapılır."),
    ("When is the course registration?", "Course registration takes place in the first week of each semester."),
    ("When is the course registration?", "The library is open on weekdays until 22:00."),
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch(target: Path) -> Path:
    from huggingface_hub import hf_hub_download

    target.mkdir(parents=True, exist_ok=True)
    for name in (*PINNED, *SMALL):
        local = Path(hf_hub_download(REPO, name, revision=REVISION, local_dir=target))
        if name in PINNED and sha256(local) != PINNED[name]:
            raise SystemExit(f"checksum mismatch for {name}")
    return target


def export(source: Path, out: Path) -> Path:
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(source)
    model = AutoModelForSequenceClassification.from_pretrained(source, torch_dtype=torch.float32).eval()
    sample = tokenizer([PAIRS[0][0]], [PAIRS[0][1]], return_tensors="pt", padding=True)
    fp32 = out / "fp32" / "model.onnx"
    fp32.parent.mkdir(parents=True, exist_ok=True)
    with torch.no_grad():
        torch.onnx.export(
            model,
            (sample["input_ids"], sample["attention_mask"]),
            str(fp32),
            input_names=["input_ids", "attention_mask"],
            output_names=["logits"],
            dynamic_axes={"input_ids": {0: "batch", 1: "tokens"}, "attention_mask": {0: "batch", 1: "tokens"}},
            opset_version=17,
            dynamo=False,
        )
    return fp32


def quantize(fp32: Path, out: Path) -> Path:
    from onnxruntime.quantization import QuantType, quantize_dynamic

    int8 = out / "model_int8.onnx"
    # Only the weight MatMuls are quantized (their B input is a constant); this keeps the peak
    # memory of the pass within a laptop's Docker limit.
    quantize_dynamic(str(fp32), str(int8), weight_type=QuantType.QInt8, extra_options={"MatMulConstBOnly": True})
    return int8


def scores(model: Path, tokenizer_file: Path) -> list[float]:
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    # One pair per run, no padding, exactly as the service scores (app/scorer.py): dynamic int8
    # quantizes activations with one scale per tensor, so a batch would make a score depend on
    # its batch-mates.
    tokenizer = Tokenizer.from_file(str(tokenizer_file))
    tokenizer.enable_truncation(max_length=512, strategy="longest_first")
    session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
    found = []
    for query, passage in PAIRS:
        encoding = tokenizer.encode(query, passage)
        feed = {
            "input_ids": np.array([encoding.ids], dtype=np.int64),
            "attention_mask": np.array([encoding.attention_mask], dtype=np.int64),
        }
        (logits,) = session.run(None, feed)
        found.append(1 / (1 + math.exp(-float(logits[0][0]))))
    return found


def check(fp32_scores: list[float], int8_scores: list[float]) -> float:
    diff = max(abs(a - b) for a, b in zip(fp32_scores, int8_scores, strict=True))
    if diff > MAX_SCORE_DIFF:
        raise SystemExit(f"int8 scores drift from fp32 by {diff:.4f}")
    for i in range(0, len(PAIRS), 2):  # each question: the relevant passage first, in both models
        for s in (fp32_scores, int8_scores):
            if not s[i] > s[i + 1]:
                raise SystemExit(f"ranking broken for pair {i}")
    return diff


def step(name: str, out: Path) -> None:
    """One heavy step in its own process: the memory torch and onnx keep after a step goes back
    to the system before the next one starts (the fp32 model alone is about 2.3 GB)."""
    subprocess.run([sys.executable, __file__, "--step", name, str(out)], check=True)


def run_step(name: str, out: Path) -> None:
    source, fp32 = out / "source", out / "fp32" / "model.onnx"
    if name == "export":
        export(source, out)
    elif name == "quantize":
        quantize(fp32, out)
    elif name == "fp32-scores":
        found = scores(fp32, source / "tokenizer.json")
        (out / "fp32_scores.json").write_text(json.dumps(found), encoding="utf-8")
    else:
        raise SystemExit(f"unknown step {name}")


def main(out_dir: str) -> None:
    out = Path(out_dir)
    source = fetch(out / "source")
    for name in ("export", "quantize", "fp32-scores"):
        step(name, out)
    final = out / "model"
    final.mkdir(exist_ok=True)
    shutil.copy(out / "model_int8.onnx", final / "model_int8.onnx")
    shutil.copy(source / "tokenizer.json", final / "tokenizer.json")
    fp32_scores = json.loads((out / "fp32_scores.json").read_text(encoding="utf-8"))
    int8_scores = scores(final / "model_int8.onnx", final / "tokenizer.json")
    diff = check(fp32_scores, int8_scores)
    manifest = {
        "source": REPO,
        "pairs": PAIRS,
        "revision": REVISION,
        "files": {name: sha256(final / name) for name in ("model_int8.onnx", "tokenizer.json")},
        "max_score_diff_int8_vs_fp32": round(diff, 5),
        "fp32_scores": [round(s, 5) for s in fp32_scores],
        "int8_scores": [round(s, 5) for s in int8_scores],
    }
    (final / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--step":
        run_step(sys.argv[2], Path(sys.argv[3]))
    else:
        main(sys.argv[1] if len(sys.argv) > 1 else "/build")
