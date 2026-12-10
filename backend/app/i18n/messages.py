"""User-facing backend messages (TR + EN). The only place Turkish text lives in backend code."""

from __future__ import annotations

from typing import Literal

Lang = Literal["tr", "en"]
DEFAULT_LANG: Lang = "tr"

PROBLEM_TITLES: dict[str, dict[Lang, str]] = {
    "invalid_request": {"tr": "İstek geçersiz.", "en": "The request is invalid."},
    "invalid_credentials": {"tr": "E-posta veya parola hatalı.", "en": "Incorrect e-mail or password."},
    "invalid_mfa_code": {"tr": "Doğrulama kodu geçersiz.", "en": "The verification code is invalid."},
    "step_up_required": {
        "tr": "Bu işlem için kimliğinizi yeniden doğrulayın.",
        "en": "Verify your identity again to continue.",
    },
    "unauthorized": {"tr": "Kimlik doğrulaması gerekli.", "en": "Authentication is required."},
    "password_too_short": {
        "tr": "Parola en az 12 karakter olmalı.",
        "en": "The password must be at least 12 characters long.",
    },
    "password_too_long": {"tr": "Parola çok uzun (en çok 128 bayt).", "en": "The password is too long (at most 128 bytes)."},
    "password_breached": {
        "tr": "Bu parola sızdırılmış parola listelerinde geçiyor; başka bir parola seçin.",
        "en": "This password appears in breached-password lists; choose another one.",
    },
    "password_invalid": {"tr": "Parola geçersiz karakterler içeriyor.", "en": "The password contains invalid characters."},
    "forbidden": {"tr": "Bu işlem için yetkiniz yok.", "en": "You are not allowed to do this."},
    "not_found": {"tr": "Kayıt bulunamadı.", "en": "Not found."},
    "method_not_allowed": {"tr": "Bu yöntem desteklenmiyor.", "en": "This method is not supported."},
    "conflict": {"tr": "İstek mevcut durumla çakışıyor.", "en": "The request conflicts with the current state."},
    "last_owner": {
        "tr": "Kurumun son sahibi (Owner) düşürülemez ya da çıkarılamaz; önce başka bir Owner atayın.",
        "en": "The institution's last owner cannot be demoted or removed; appoint another owner first.",
    },
    "slug_taken": {"tr": "Bu kısa ad bu kurumda zaten kullanılıyor.", "en": "This short name is already used in this institution."},
    "bot_limit_reached": {"tr": "Kurumun bot sayısı üst sınırına ulaştı.", "en": "The institution has reached its bot limit."},
    "payload_too_large": {"tr": "Gönderilen veri çok büyük.", "en": "The payload is too large."},
    "export_too_large": {"tr": "Dışa aktarılacak kayıt sayısı sınırı aşıyor; tarih ya da eylem filtresiyle daraltın.", "en": "Too many entries to export; narrow it with a date or action filter."},
    "unsupported_type": {"tr": "Bu dosya türü desteklenmiyor.", "en": "This file type is not supported."},
    "rate_limited": {"tr": "Çok fazla istek gönderildi, lütfen biraz bekleyin.", "en": "Too many requests, please wait a moment."},
    "usage_limit_reached": {"tr": "Soru hakkınız doldu.", "en": "You have used all your questions for now."},
    "budget_exhausted": {"tr": "Bu asistanın kullanım bütçesi doldu.", "en": "This assistant's usage budget is exhausted."},
    "origin_not_allowed": {"tr": "Bu site için erişim izni yok.", "en": "This site is not allowed."},
    "human_check_failed": {"tr": "Doğrulama başarısız oldu.", "en": "Verification failed."},
    "service_degraded": {"tr": "Hizmet geçici olarak kısıtlı çalışıyor.", "en": "The service is temporarily degraded."},
    "internal": {"tr": "Beklenmeyen bir hata oluştu.", "en": "An unexpected error occurred."},
}


def negotiate_language(accept_language: str | None) -> Lang:
    """Pick tr/en from an Accept-Language header; tolerant of any input (CON-031)."""
    if not accept_language:
        return DEFAULT_LANG
    best: tuple[float, Lang] | None = None
    for part in accept_language.split(",")[:20]:
        pieces = part.strip().split(";")
        tag = pieces[0].strip().lower()
        primary = tag.split("-", 1)[0]
        if primary not in ("tr", "en"):
            continue
        quality = 1.0
        for param in pieces[1:]:
            key, _, value = param.strip().partition("=")
            if key.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        if not 0.0 < quality <= 1.0:
            continue
        lang: Lang = "tr" if primary == "tr" else "en"
        if best is None or quality > best[0]:
            best = (quality, lang)
    return best[1] if best else DEFAULT_LANG


def problem_title(code: str, lang: Lang) -> str:
    titles = PROBLEM_TITLES.get(code) or PROBLEM_TITLES["internal"]
    return titles[lang]
