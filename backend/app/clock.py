"""Application clock.

Time-dependent services read the time through a `Clock` instead of calling
`datetime.now` themselves, so tests can freeze and advance it (testing rule:
no wall-clock asserts). The app keeps its clock on `app.state.clock`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(UTC)
