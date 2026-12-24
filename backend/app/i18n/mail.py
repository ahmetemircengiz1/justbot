"""User-facing e-mail texts (TR + EN). Invites go out in both languages: the
invitee has no account yet, so there is no language preference to honour."""

from __future__ import annotations

from datetime import datetime
from typing import Any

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


SCOPE_NAMES = {
    "metadata": {"tr": "üst bilgi (ayarlar, üyeler, bot ve kaynak bilgileri)", "en": "metadata (settings, members, bot and source details)"},
    "content": {"tr": "içerik (konuşmalar, mesajlar, belgeler dahil)", "en": "content (including conversations, messages, documents)"},
}

SUPPORT_EVENTS = {
    "granted": {
        "subject": "justbot: destek erişimi verildi / support access granted",
        "tr": "\"{institution}\" kurumunda {staff} adresli platform personeline {scope} kapsamında destek erişimi verildi; izin {expires} tarihine kadar geçerli.",
        "en": "Support access with {scope_en} scope was granted to platform staff {staff} for \"{institution}\"; it is valid until {expires}.",
    },
    "revoked": {
        "subject": "justbot: destek erişimi iptal edildi / support access revoked",
        "tr": "\"{institution}\" kurumunda {staff} adresli personelin destek erişimi iptal edildi.",
        "en": "Support access of staff {staff} for \"{institution}\" was revoked.",
    },
    "accessed": {
        "subject": "justbot: personel kurum verinize erişti / staff accessed your data",
        "tr": "{staff} adresli platform personeli \"{institution}\" kurumunun verisine {scope} kapsamındaki izinle erişti ({when}). Tüm erişimler denetim kaydında; bu bildirim izin başına saatte en çok bir kez gönderilir.",
        "en": "Platform staff {staff} accessed data of \"{institution}\" under the {scope_en} grant ({when}). Every access is in the audit log; this notice is sent at most once an hour per grant.",
    },
}


def support_message(
    *, to: str, event: str, institution_name: str, staff_email: str, scope: str, at: datetime
) -> MailMessage:
    """Owner notices for support access (SEC-051): grant, revocation, access."""
    texts = SUPPORT_EVENTS[event]
    names = SCOPE_NAMES[scope]
    stamp = at.strftime("%Y-%m-%d %H:%M UTC")
    values = {
        "institution": institution_name,
        "staff": staff_email,
        "scope": names["tr"],
        "scope_en": names["en"],
        "expires": stamp,
        "when": stamp,
    }
    text = (
        "Merhaba,\n\n"
        + texts["tr"].format(**values)
        + "\nİzinleri panelde Üyeler > Destek erişimi bölümünden görebilir ve iptal edebilirsiniz.\n\n---\n\nHello,\n\n"
        + texts["en"].format(**values)
        + "\nYou can review and revoke grants in the panel under Members > Support access.\n"
    )
    return MailMessage(to=to, subject=texts["subject"], text=text, tag=f"support_{event}")


BUDGET_NAMES = {
    "institution": {"tr": "aylık kurum token bütçesinin", "en": "monthly institution token budget"},
    "bot": {"tr": "\"{bot}\" botunun günlük token bütçesinin", "en": "daily token budget of the bot \"{bot}\""},
}


def domain_lapsed_message(*, to: str, institution_name: str, hostname: str) -> MailMessage:
    """The owners' notice when a domain's proof is gone (ING-080): its pages are no longer crawled."""
    text = (
        "Merhaba,\n\n"
        f"\"{institution_name}\" kurumunun {hostname} alan adı doğrulaması düştü: doğrulama kaydı bulunamadı ya da "
        "siteye üç gündür ulaşılamıyor. Bu alan adının sayfaları taranmıyor; önceden alınan içerik aramada kalır. "
        "Kaydı yeniden yayınlayıp panelde \"Alan adları\" sayfasından denetleyin.\n\n---\n\nHello,\n\n"
        f"The domain {hostname} of \"{institution_name}\" is no longer verified: its record was not found, or the site "
        "has been unreachable for three days. Its pages are not crawled; content fetched before stays searchable. "
        "Publish the record again and check it on the \"Domains\" page of the panel.\n"
    )
    return MailMessage(to=to, subject="justbot: alan adı doğrulaması düştü / domain no longer verified", text=text, tag="domain_lapsed")


def contract_data_deleted_message(*, to: str, institution_name: str) -> MailMessage:
    """The owners' confirmation that an ended institution's data was deleted (SEC-135)."""
    text = (
        "Merhaba,\n\n"
        f"\"{institution_name}\" kurumunun sözleşmesi sona erdiği için verileri (belgeler, içerik parçaları, "
        "konuşmalar, API anahtarları, widget'lar ve kullanım kayıtları) silindi. Yasal olarak saklanması gereken "
        "denetim kayıtları dışında kurumdan veri kalmadı. Hesabınız başka kurumlara üyeliğiniz için durur.\n\n"
        "---\n\nHello,\n\n"
        f"The contract of \"{institution_name}\" has ended, so its data (documents, content chunks, conversations, "
        "API keys, widgets and usage records) has been deleted. Nothing of the institution remains except the audit "
        "records the law requires us to keep. Your account stays for your other memberships.\n"
    )
    return MailMessage(to=to, subject="justbot: kurum verileri silindi / institution data deleted", text=text, tag="contract_data_deleted")


def budget_message(*, to: str, budget: str, institution_name: str, bot_name: str, percent: int) -> MailMessage:
    """The owners' notice when a token budget passes its warning share (SEC-063): once a period."""
    names = BUDGET_NAMES[budget]
    tr_name, en_name = names["tr"].format(bot=bot_name), names["en"].format(bot=bot_name)
    text = (
        "Merhaba,\n\n"
        f"\"{institution_name}\" kurumunda {tr_name} %{percent}'i kullanıldı. "
        "Bütçe dolduğunda yeni cevap üretilmez; önbellekteki cevaplar ve kaynak listesi çalışmaya devam eder. "
        "Bütçe dönem başında yenilenir.\n\n---\n\nHello,\n\n"
        f"{percent}% of the {en_name} of \"{institution_name}\" has been used. "
        "When it runs out no new answers are generated; cached answers and source lists keep working. "
        "The budget renews at the start of its period.\n"
    )
    return MailMessage(to=to, subject="justbot: token bütçesi uyarısı / token budget warning", text=text, tag=f"budget_{budget}")


def _usd(micro: int | None, unknown: str) -> str:
    return unknown if micro is None else f"${micro / 1_000_000:,.2f}"


def _share(part: int, whole: int) -> str:
    return "-" if whole <= 0 else f"{100 * part / whole:.1f}"


def usage_report_message(*, to: str, institution_name: str, period: str, totals: Any) -> MailMessage:
    """The owners' monthly usage summary (OPS-080): figures only, no question text."""
    answers = totals.answered + totals.refused
    tr_cost = _usd(totals.cost_micro_usd, "fiyat tanımlı değil")
    en_cost = _usd(totals.cost_micro_usd, "no price set")
    per_q = None if totals.cost_micro_usd is None or totals.questions == 0 else totals.cost_micro_usd // totals.questions
    text = (
        "Merhaba,\n\n"
        f"\"{institution_name}\" kurumunun {period} kullanım özeti:\n"
        f"- Soru: {totals.questions}, cevaplanan: {totals.answered}, reddedilen: {totals.refused}"
        f" (LLM'e gitmeden: {totals.refused_without_llm})\n"
        f"- Önbellek isabeti: %{_share(totals.cache_hits, answers)}\n"
        f"- Token: {totals.tokens_in} girdi, {totals.tokens_out} çıktı\n"
        f"- Tahmini maliyet: {tr_cost} (soru başına {_usd(per_q, '-')})\n\n"
        "Günlük ayrıntı panelin gösterge sayfasında.\n\n---\n\nHello,\n\n"
        f"Usage summary of \"{institution_name}\" for {period}:\n"
        f"- Questions: {totals.questions}, answered: {totals.answered}, refused: {totals.refused}"
        f" (without the LLM: {totals.refused_without_llm})\n"
        f"- Cache hits: {_share(totals.cache_hits, answers)}%\n"
        f"- Tokens: {totals.tokens_in} in, {totals.tokens_out} out\n"
        f"- Estimated cost: {en_cost} (per question {_usd(per_q, '-')})\n\n"
        "The daily figures are on the dashboard page of the panel.\n"
    )
    return MailMessage(to=to, subject=f"justbot: {period} kullanım özeti / usage summary", text=text, tag="usage_report")
