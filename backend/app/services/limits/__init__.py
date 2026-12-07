"""Rate limits and lockouts on Redis (SEC-043, SEC-062, SEC-065).

Every limit fails closed: when Redis cannot answer, the caller gets
`LimiterUnavailable` (503 service_degraded), never an unlimited pass.
"""

from __future__ import annotations

from app.services.limits.base import LimitDecision, LimiterUnavailable
from app.services.limits.lockout import AccountLockout
from app.services.limits.sliding_window import SlidingWindowLimiter

__all__ = ["AccountLockout", "LimitDecision", "LimiterUnavailable", "SlidingWindowLimiter"]
