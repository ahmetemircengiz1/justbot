"""User-facing e-mail texts (TR + EN). Invites go out in both languages: the
invitee has no account yet, so there is no language preference to honour."""

from __future__ import annotations

from datetime import datetime

from app.providers.mailer import MailMessage

ROLE_NAMES = {
    "owner": {"tr": "Sahip (Owner)", "en": "Owner"},
    "editor": {"tr": "Editör", "en": "Editor"},
    "viewer": {"tr": "Görüntüleyici", "en": "Viewer"},
}


def invite_message(*, to: str, institution_name: str, role: str, link: str, expires_at: datetime) -> MailMessage:
    """The invite mail. `link` carries the token; it appears only in this body."""
    names = ROLE_NAMES.get(role, {"tr": role, "en": role})
    expires = expires_at.strftime("%Y-%m-%d %H:%M UTC")
    text = (
        f"Merhaba,\n\n"
        f"justbot üzerinde \"{institution_name}\" kurumuna {names['tr']} rolüyle davet edildiniz.\n"
        f"Daveti kabul etmek için aşağıdaki bağlantıyı açın (tek kullanımlık, {expires} tarihine kadar geçerli):\n\n"
        f"{link}\n\n"
        f"Bu daveti beklemiyorsanız bu e-postayı yok sayabilirsiniz; bağlantıyı kimseyle paylaşmayın.\n\n"
        f"---\n\n"
        f"Hello,\n\n"
        f"You have been invited to \"{institution_name}\" on justbot as {names['en']}.\n"
        f"Open the link below to accept (single use, valid until {expires}):\n\n"
        f"{link}\n\n"
        f"If you did not expect this invitation, ignore this e-mail; do not share the link.\n"
    )
    return MailMessage(to=to, subject="justbot daveti / justbot invitation", text=text, tag="invite")
