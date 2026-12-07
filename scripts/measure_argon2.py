"""Measure Argon2id hash latency for candidate parameters (SEC-042, CON-050).

Prints one line per (time_cost, memory_kib, parallelism) with n, p50, p95, p99
in milliseconds. Run where the API runs (same image, same CPU/memory limits),
e.g. `docker compose exec -T api python - < scripts/measure_argon2.py`.
Only argon2-cffi is imported, so it runs in the API container as is.
"""

from __future__ import annotations

import os
import platform
import statistics
import time

from argon2 import PasswordHasher, Type

GRID = [(2, 19_456, 1), (2, 47_104, 1), (3, 65_536, 1), (2, 65_536, 1), (4, 65_536, 1), (3, 131_072, 1)]
RUNS = int(os.environ.get("ARGON2_RUNS", "25"))


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))]


def main() -> None:
    print(f"env python={platform.python_version()} machine={platform.machine()} cpus={os.cpu_count()} runs={RUNS}")
    for t, m, p in GRID:
        hasher = PasswordHasher(time_cost=t, memory_cost=m, parallelism=p, hash_len=32, salt_len=16, type=Type.ID)
        hasher.hash("warm-up-password")
        samples = []
        for i in range(RUNS):
            start = time.perf_counter()
            hasher.hash(f"measurement-password-{i}")
            samples.append((time.perf_counter() - start) * 1000)
        print(
            f"t={t} m_kib={m} p={p} n={RUNS} p50={statistics.median(samples):.0f}ms "
            f"p95={percentile(samples, 0.95):.0f}ms p99={percentile(samples, 0.99):.0f}ms"
        )


if __name__ == "__main__":
    main()
