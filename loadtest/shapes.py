"""The four EVL-080 scenarios as Locust load shapes. The locustfile binds exactly one of them,
chosen by LOADTEST_SCENARIO, so Locust sees a single shape.

The answer itself takes about 1.8 s (paced fake LLM: ~0.6 s first token + 48 words at 40/s),
so a user asking every PACING_S seconds gives users / PACING_S questions a second.
"""

from __future__ import annotations

import os

from locust import LoadTestShape

PACING_S = 4.0
SCALE = float(os.environ.get("LOADTEST_SCALE", "1"))  # the smoke profile runs a fraction of it


def users(rate_per_s: float) -> int:
    return max(1, round(rate_per_s * PACING_S * SCALE))


class Steady(LoadTestShape):
    """50 questions a second for 15 minutes (after a one-minute ramp)."""

    duration_s = 16 * 60 * SCALE

    def tick(self):
        t = self.get_run_time()
        if t > self.duration_s:
            return None
        return users(50), max(1.0, users(50) / 60)


class Spike(LoadTestShape):
    """10 q/s, then up to 200 q/s within 10 seconds, held 2 minutes, back to 10 q/s."""

    def tick(self):
        t = self.get_run_time()
        base, peak = users(10), users(200)
        if t < 60:
            return base, max(1.0, base / 10)
        if t < 60 + 10 + 120:
            return peak, max(1.0, (peak - base) / 10)
        if t < 60 + 10 + 120 + 60:
            return base, float(peak)
        return None


class Streams(LoadTestShape):
    """2,000 streams open at once: users that ask again as soon as an answer ends."""

    def tick(self):
        t = self.get_run_time()
        target = max(1, round(2000 * SCALE))
        if t > 5 * 60:
            return None
        return target, max(1.0, target / 60)


class Abuse(LoadTestShape):
    """One address, many sessions, for three minutes: the session limit per address, the
    question allowance per session and the budgets must hold."""

    def tick(self):
        if self.get_run_time() > 3 * 60:
            return None
        return max(1, round(50 * SCALE)), 10.0


SHAPES = {"steady": Steady, "spike": Spike, "streams": Streams, "abuse": Abuse}
