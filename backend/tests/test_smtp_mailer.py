# covers: SEC-040, SEC-080
"""SMTP adapter against a scripted smtplib (no sockets): TLS modes, login, error mapping, settings."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

import pytest
from pydantic import SecretStr, ValidationError

from app.config import Environment, Settings
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.mailer import MailMessage
from app.providers.smtp_mailer import SmtpMailer

MESSAGE = MailMessage(to="owner@uni.edu.tr", subject="Konu / Subject", text="Merhaba ğüşiöç", tag="invite")


class ScriptedSmtp:
    calls: list[tuple] = []
    fail: Exception | None = None

    def __init__(self, host, port, timeout=None, context=None):
        ScriptedSmtp.calls.append(("connect", type(self).__name__, host, port, context is not None))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        ScriptedSmtp.calls.append(("starttls", context is not None))

    def login(self, user, password):
        ScriptedSmtp.calls.append(("login", user))

    def send_message(self, mail: EmailMessage):
        if ScriptedSmtp.fail is not None:
            raise ScriptedSmtp.fail
        ScriptedSmtp.calls.append(("send", mail["To"], mail["From"], mail["Subject"], mail.get_content()))


class ScriptedSmtpSsl(ScriptedSmtp):
    pass


@pytest.fixture(autouse=True)
def scripted(monkeypatch):
    ScriptedSmtp.calls = []
    ScriptedSmtp.fail = None
    monkeypatch.setattr(smtplib, "SMTP", ScriptedSmtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", ScriptedSmtpSsl)


def mailer(security: str = "starttls", **kw) -> SmtpMailer:
    return SmtpMailer(host="smtp.test", port=587, security=security, sender="no-reply@justbot.test", **kw)


async def test_starttls_with_login_sends_the_message() -> None:
    await mailer(username="u", password="p").send(MESSAGE)
    assert ScriptedSmtp.calls[0] == ("connect", "ScriptedSmtp", "smtp.test", 587, False)
    assert ScriptedSmtp.calls[1] == ("starttls", True)
    assert ScriptedSmtp.calls[2] == ("login", "u")
    sent = ScriptedSmtp.calls[3]
    assert sent[:4] == ("send", MESSAGE.to, "no-reply@justbot.test", MESSAGE.subject)
    assert "ğüşiöç" in sent[4]


async def test_implicit_tls_uses_a_verifying_context() -> None:
    await mailer("tls").send(MESSAGE)
    assert ScriptedSmtp.calls[0] == ("connect", "ScriptedSmtpSsl", "smtp.test", 587, True)
    assert ("starttls", True) not in ScriptedSmtp.calls


async def test_plain_mode_skips_tls_and_login_without_username() -> None:
    await mailer("none").send(MESSAGE)
    assert [c[0] for c in ScriptedSmtp.calls] == ["connect", "send"]


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (smtplib.SMTPAuthenticationError(535, b"no"), ProviderErrorKind.AUTH),
        (TimeoutError(), ProviderErrorKind.TIMEOUT),
        (ConnectionRefusedError(), ProviderErrorKind.UNAVAILABLE),
        (smtplib.SMTPRecipientsRefused({}), ProviderErrorKind.UNAVAILABLE),
    ],
)
async def test_failures_become_provider_errors_without_details(error, kind) -> None:
    ScriptedSmtp.fail = error
    with pytest.raises(ProviderError) as caught:
        await mailer().send(MESSAGE)
    assert caught.value.kind is kind
    assert MESSAGE.to not in str(caught.value) and MESSAGE.to not in caught.value.detail


async def test_header_injection_is_a_bad_request() -> None:
    with pytest.raises(ProviderError) as caught:
        await mailer().send(MailMessage(to="a@b.tr\r\nBcc: x@evil.com", subject="s", text="t", tag="invite"))
    assert caught.value.kind is ProviderErrorKind.BAD_REQUEST
    assert not [c for c in ScriptedSmtp.calls if c[0] == "send"]


def test_settings_refuse_plain_smtp_outside_local(strong_secrets) -> None:
    base = {k: SecretStr(v) for k, v in strong_secrets.items()}
    with pytest.raises(ValidationError, match="SMTP_SECURITY=none"):
        Settings(justbot_env=Environment.STAGING, provider_mode="real", gemini_api_key="test-key", llm_model_id="gemini-3-test-llm-001",
                 smtp_host="smtp.test", smtp_security="none", mail_from="no-reply@justbot.test", **base)
    with pytest.raises(ValidationError, match="MAIL_FROM"):
        Settings(justbot_env=Environment.LOCAL, smtp_host="smtp.test", mail_from="Name <x@y.z>")
    with pytest.raises(ValidationError):
        Settings(justbot_env=Environment.LOCAL, platform_allowed_cidrs=["10.0.0.1/8"])
    ok = Settings(justbot_env=Environment.LOCAL, platform_allowed_cidrs=["10.0.0.0/8", " ", "::1/128"])
    assert ok.platform_allowed_cidrs == ["10.0.0.0/8", "::1/128"]
