"""Mailer port: transactional e-mail (verification, invites, alerts)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class MailMessage:
    to: str
    subject: str
    text: str
    tag: str  # event name for metrics, e.g. "invite"; never contains personal data


class Mailer(ABC):
    name: str

    @abstractmethod
    async def send(self, message: MailMessage) -> None:
        """Deliver or raise ProviderError. Implementations never log the address or body."""
