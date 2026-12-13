"""Reranker latency (RAG-041: 400 ms for 20 candidates). Measures a running reranker over HTTP.

Usage: RERANKER_SECRET=... python loadtest/rerank_bench.py http://127.0.0.1:18800 [runs] [passages]
Prints p50/p95/p99 of the whole call and the busy (503) rate of two calls at once. A failed timed
call (an error, or no answer within BENCH_TIMEOUT_S, default 120) stops the run: percentiles of
the successful calls alone would hide the slow tail. The secret comes from the environment only
and is never printed.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request

QUERY = "Bütünleme sınavına hangi öğrenciler girebilir ve başvuru ne zaman yapılır?"
SENTENCES = [
    "Bütünleme sınavına, dönem sonu sınavında başarısız olan ya da sınava girmeyen öğrenciler girebilir.",
    "Başvurular öğrenci bilgi sistemi üzerinden, akademik takvimde ilan edilen tarihler arasında yapılır.",
    "Ders kaydı her yarıyılın başında danışman onayı ile kesinleşir ve ekle-bırak haftasında değiştirilebilir.",
    "Staj defteri, stajın bitiminden sonraki iki hafta içinde bölüm staj komisyonuna teslim edilir.",
    "Yurt başvuruları güz yarıyılı öncesinde çevrim içi yapılır ve sonuçlar e-posta ile duyurulur.",
    "Mazeret sınavı için sağlık raporu, raporun bitiminden itibaren beş iş günü içinde dekanlığa verilir.",
]


def passage(i: int, words: int) -> str:
    """About `words` Turkish words: a header and sentences in a rotating order (~1.6 tokens a word)."""
    text = f"Yönetmelik > Madde {i + 3} > Sınavlar. "
    k = i
    while len(text.split()) < words:
        text += SENTENCES[k % len(SENTENCES)] + " "
        k += 1
    return text.strip()


TIMEOUT_S = float(os.environ.get("BENCH_TIMEOUT_S", "120"))


def call(url: str, secret: str, body: bytes) -> tuple[int, float]:
    request = urllib.request.Request(
        url + "/rerank", data=body, method="POST",
        headers={"Authorization": f"Bearer {secret}", "Content-Type": "application/json"},
    )
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    except (urllib.error.URLError, OSError):  # timeout, refused, reset: a failure, never a crash
        status = 0
    return status, (time.perf_counter() - start) * 1000


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def main() -> None:
    url = sys.argv[1].rstrip("/")
    runs = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    count = int(sys.argv[3]) if len(sys.argv) > 3 else 20
    words = int(os.environ.get("BENCH_WORDS", "250"))
    secret = os.environ["RERANKER_SECRET"]
    body = json.dumps({"query": QUERY, "passages": [passage(i, words) for i in range(count)]}).encode()
    for _ in range(3):  # warm-up
        call(url, secret, body)
    times = []
    for run in range(runs):
        status, ms = call(url, secret, body)
        if status != 200:
            reason = "no answer in time or no connection" if status == 0 else f"HTTP {status}"
            raise SystemExit(f"timed call {run + 1} failed after {ms:.0f} ms ({reason}); no percentiles")
        times.append(ms)
    print(f"passages={count} words~{words} runs={runs} timeout_s={TIMEOUT_S:g}")
    print(f"p50={statistics.median(times):.0f} ms  p95={percentile(times, 0.95):.0f} ms  "
          f"p99={percentile(times, 0.99):.0f} ms  max={max(times):.0f} ms")
    busy = 0
    for _ in range(10):  # two calls at once: the second should get 503 busy, never wait in a queue
        results: list[int] = []
        threads = [threading.Thread(target=lambda: results.append(call(url, secret, body)[0])) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        busy += results.count(503)
    print(f"concurrent pairs=10 busy_503={busy}")


if __name__ == "__main__":
    main()
