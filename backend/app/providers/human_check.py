"""HumanCheck port (SEC-064): verifies a captcha token server-side."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class HumanCheckResult:
    ok: bool
    reason: str = ""  # machine code such as "invalid_token", "expired"; for logs/metrics
    hostname: str = ""  # the page host the token was solved on, when the verifier says


class HumanCheck(ABC):
    name: str

    @abstractmethod
    async def verify(self, token: str, *, action: str, remote_ip: str | None = None) -> HumanCheckResult:
        """Never raises for a bad token (returns ok=False); raises ProviderError when the verifier is unreachable."""
