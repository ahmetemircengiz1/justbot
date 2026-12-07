"""SMTP adapter for the Mailer port (standard library, run off the event loop).

TLS is required outside local/test (`Settings` refuses SMTP_SECURITY=none
there). Header values come from `EmailMessage`, which rejects line breaks,
so a recipient or subject cannot inject headers. Nothing here logs an
address, a subject or a body; failures surface as ProviderError with the
exception class only.
"""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Literal

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.mailer import Mailer, MailMessage


@dataclass
class SmtpMailer(Mailer):
    host: str
    port: int
    security: Literal["tls", "starttls", "none"]
    sender: str
    username: str = ""
    password: str = ""
    timeout: float = 15.0
    name: str = "smtp"

    def _build(self, message: MailMessage) -> EmailMessage:
        mail = EmailMessage()
        mail["From"] = self.sender
        mail["To"] = message.to
        mail["Subject"] = message.subject
        mail["Message-ID"] = make_msgid(domain=self.sender.rpartition("@")[2])
        mail.set_content(message.text, charset="utf-8")
        return mail

    def _send_sync(self, mail: EmailMessage) -> None:
        context = ssl.create_default_context()
        if self.security == "tls":
            client: smtplib.SMTP = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=context)
        else:
            client = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
        with client:
            if self.security == "starttls":
                client.starttls(context=context)
            if self.username:
                client.login(self.username, self.password)
            client.send_message(mail)

    async def send(self, message: MailMessage) -> None:
        try:
            mail = self._build(message)
        except (ValueError, TypeError) as exc:
            raise ProviderError(ProviderErrorKind.BAD_REQUEST, self.name, type(exc).__name__) from None
        try:
            await asyncio.to_thread(self._send_sync, mail)
        except smtplib.SMTPAuthenticationError as exc:
            raise ProviderError(ProviderErrorKind.AUTH, self.name, type(exc).__name__) from None
        except TimeoutError as exc:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, type(exc).__name__) from None
        except (OSError, smtplib.SMTPException) as exc:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(exc).__name__) from None
