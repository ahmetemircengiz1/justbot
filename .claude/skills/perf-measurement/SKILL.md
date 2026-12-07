---
name: perf-measurement
description: Measure, do not guess. Use for any performance, latency, capacity or cost claim or optimisation.
---

# Performance measurement (CON-050, P4)

- Every claim is labelled **CONFIRMED** (command + output + machine), **REFUTED** (measurement shows otherwise) or **OPEN** (not measured yet).
- Record in `docs/perf/<YYYY-MM-DD>-<slug>.md`: hypothesis, command, environment (CPU, RAM, versions), raw numbers (p50/p95/p99, n), conclusion.
- Use the stage timings in `query_traces` and the Prometheus histograms; for load use `loadtest/` (Locust, fake LLM) — EVL-080/081.
- Latency budget reference: Spec 03 §14. A change that moves a stage past its budget needs a measurement in the PR.
- Before proposing an optimisation, check `docs/perf/` for refuted ideas.
