"""User-facing backend messages (TR + EN). The only place Turkish text lives in backend code."""

from __future__ import annotations

from typing import Any, Literal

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
    "invalid_transition": {"tr": "Botun şu anki durumu bu değişikliğe izin vermiyor.", "en": "The bot's current status does not allow this change."},
    "gate_required": {"tr": "Yayından önce botun güncel içeriği yayın kapısından geçmeli (son 24 saat).", "en": "Before publishing, the bot's current content must go through the publish gate (last 24 hours)."},
    "gate_failed": {"tr": "Bot yayın kapısından geçemedi; yalnızca kurum sahibi gerekçe yazarak yine de yayınlayabilir.", "en": "The bot did not pass the publish gate; only an owner can still publish it, with a reason."},
    "gate_changed": {"tr": "Bu arada yeni bir yayın kapısı sonucu çıktı; önce onu inceleyin.", "en": "A newer publish gate result came in meanwhile; read it first."},
    "gate_security_failed": {"tr": "Bot yayın kapısının güvenlik testlerinden geçemedi; bu sonuçla yayınlanamaz.", "en": "The bot failed the publish gate's security tests; it cannot be published with this result."},
    "question_empty": {"tr": "Lütfen bir soru yazın.", "en": "Please type a question."},
    "invalid_student_number_format": {
        "tr": "Öğrenci numarası deseni geçersiz: # rakam, A harf yerine geçer; harf, rakam, nokta, eğik çizgi ve tire kullanılabilir; en çok 32 karakter ve en az altı # gerekir.",
        "en": "The student number format is invalid: # stands for a digit and A for a letter; letters, digits, dot, slash and hyphen are allowed; at most 32 characters and at least six #.",
    },
    "invalid_retention_days": {
        "tr": "Saklama süresi 1 ile 90 gün arasında olmalı.",
        "en": "The retention period must be between 1 and 90 days.",
    },
    "gap_resolved": {
        "tr": "Bu bilgi boşluğu zaten kapatılmış.",
        "en": "This knowledge gap is already closed.",
    },
    "search_unavailable": {
        "tr": "Arama şu anda yapılamıyor; lütfen biraz sonra tekrar deneyin.",
        "en": "Search is unavailable right now; please try again shortly.",
    },
    "conversation_busy": {
        "tr": "Önceki sorunuz hâlâ cevaplanıyor; lütfen bitmesini bekleyin.",
        "en": "Your previous question is still being answered; please wait for it to finish.",
    },
    "maintenance": {
        "tr": "Hizmet kısa bir bakımda; lütfen biraz sonra tekrar deneyin.",
        "en": "The service is in brief maintenance; please try again shortly.",
    },
    "question_too_long": {
        "tr": "Soru çok uzun; en fazla 1000 karakter yazabilirsiniz.",
        "en": "The question is too long; the limit is 1000 characters.",
    },
    "version_type_mismatch": {
        "tr": "Yeni sürüm, belgenin ilk yüklendiği dosya türünde olmalı; notlar dosya olarak güncellenemez.",
        "en": "A new version must have the document's file type; notes cannot be replaced by a file.",
    },
    "not_in_review": {"tr": "Bu parça inceleme kuyruğunda değil.", "en": "This chunk is not in the review queue."},
    "bot_limit_reached": {"tr": "Kurumun bot sayısı üst sınırına ulaştı.", "en": "The institution has reached its bot limit."},
    "payload_too_large": {"tr": "Gönderilen veri çok büyük.", "en": "The payload is too large."},
    "export_too_large": {"tr": "Dışa aktarılacak kayıt sayısı sınırı aşıyor; tarih ya da eylem filtresiyle daraltın.", "en": "Too many entries to export; narrow it with a date or action filter."},
    "unsupported_type": {"tr": "Bu dosya türü desteklenmiyor.", "en": "This file type is not supported."},
    "archive_bomb": {
        "tr": "Dosya açıldığında güvenli sınırları aşıyor; yüklenmedi.",
        "en": "The file expands beyond safe limits when opened; it was not uploaded.",
    },
    "empty_document": {"tr": "Dosya boş ya da okunabilir metin içermiyor.", "en": "The file is empty or has no readable text."},
    "storage_quota_exceeded": {
        "tr": "Kurumun dosya depolama kotası doldu; yer açmak için eski belgeleri kaldırın.",
        "en": "The institution's storage quota is full; remove old documents to make room.",
    },
    "request_in_progress": {
        "tr": "Aynı istek hâlâ işleniyor; biraz sonra yeniden deneyin.",
        "en": "The same request is still being processed; try again shortly.",
    },
    "idempotency_key_reused": {
        "tr": "Bu Idempotency-Key başka bir istekte kullanılmış.",
        "en": "This Idempotency-Key was used for a different request.",
    },
    "domain_unverified": {
        "tr": "Bu adres için doğrulanmış bir alan adı yok. Önce alan adını doğrulayın.",
        "en": "There is no verified domain for this address. Verify the domain first.",
    },
    "domain_in_use": {
        "tr": "Bu alan adını kullanan tarama hedefleri var. Önce onları silin.",
        "en": "Crawl targets use this domain. Remove them first.",
    },
    "duplicate_document": {
        "tr": "Bu dosya bu botta zaten yüklü.",
        "en": "This file is already uploaded to this bot.",
    },
    "request_timeout": {
        "tr": "Yükleme zamanında tamamlanmadı; bağlantınızı kontrol edip yeniden deneyin.",
        "en": "The upload did not finish in time; check your connection and try again.",
    },
    "rate_limited": {"tr": "Çok fazla istek gönderildi, lütfen biraz bekleyin.", "en": "Too many requests, please wait a moment."},
    "usage_limit_reached": {"tr": "Soru hakkınız doldu.", "en": "You have used all your questions for now."},
    "budget_exhausted": {"tr": "Bu asistanın kullanım bütçesi doldu.", "en": "This assistant's usage budget is exhausted."},
    "origin_not_allowed": {"tr": "Bu site için erişim izni yok.", "en": "This site is not allowed."},
    "human_check_failed": {"tr": "Doğrulama başarısız oldu.", "en": "Verification failed."},
    "service_degraded": {"tr": "Hizmet geçici olarak kısıtlı çalışıyor.", "en": "The service is temporarily degraded."},
    "internal": {"tr": "Beklenmeyen bir hata oluştu.", "en": "An unexpected error occurred."},
}


# Ingestion job outcomes (Spec 02 §12). No internal detail: no paths, library names or
# stack traces (ING-120). `injection_flagged` is a warning on a finished job.
JOB_MESSAGES: dict[str, dict[Lang, str]] = {
    "unsupported_type": {"tr": "Bu dosya türü desteklenmiyor.", "en": "This file type is not supported."},
    "too_large": {
        "tr": "Dosya izin verilen boyutu ya da karmaşıklığı aşıyor; belgeyi bölüp parçaları ayrı yükleyin.",
        "en": "The file exceeds the allowed size or complexity; split it and upload the parts.",
    },
    "too_many_pages": {"tr": "Belgenin sayfa sayısı sınırı aşıyor.", "en": "The document has too many pages."},
    "archive_bomb": {
        "tr": "Dosya açıldığında güvenli sınırları aşıyor; yüklenmedi.",
        "en": "The file expands beyond safe limits when opened; it was not processed.",
    },
    "encrypted_pdf": {
        "tr": "Parola korumalı belge işlenemiyor; parolasız sürümünü yükleyin.",
        "en": "Password-protected documents cannot be processed; upload a version without a password.",
    },
    "parse_timeout": {
        "tr": "Belge zamanında işlenemedi; daha küçük parçalara bölerek yeniden deneyin.",
        "en": "The document could not be processed in time; try splitting it into smaller files.",
    },
    "ocr_failed": {
        "tr": "Taranmış sayfalardaki metin okunamadı.",
        "en": "The text on the scanned pages could not be read.",
    },
    "empty_document": {"tr": "Belgede okunabilir metin bulunamadı.", "en": "No readable text was found in the document."},
    "corrupt_document": {
        "tr": "Dosya bozuk ya da okunamıyor; belgeyi yeniden kaydedip tekrar yükleyin.",
        "en": "The file is damaged or unreadable; save the document again and upload it once more.",
    },
    "injection_flagged": {
        "tr": "Belgede talimat gibi görünen ifadeler bulundu; ilgili bölümler incelemenizi bekliyor.",
        "en": "Parts of the document look like instructions; those passages are waiting for your review.",
    },
    "embedding_quota": {
        "tr": "Belge şu an dizinlenemedi (kota doldu); daha sonra yeniden deneyin.",
        "en": "The document could not be indexed right now (quota reached); try again later.",
    },
    "internal": {"tr": "Belge işlenirken beklenmeyen bir hata oluştu.", "en": "An unexpected error occurred while processing the document."},
    # The publish gate's (#131).
    "insufficient_content": {
        "tr": "Yayın kapısı için yeterli içerik yok: botun belgelerinden 30 soru üretilemedi. Belge ekleyip yeniden deneyin.",
        "en": "Not enough content for the publish gate: 30 questions could not be written from the bot's documents. Add documents and try again.",
    },
    "budget_exhausted": {
        "tr": "Token bütçesi (kurumun aylık ya da botun günlük yayın kapısı bütçesi) yayın kapısını tamamlamaya yetmedi; bütçe yenilenince yeniden deneyin.",
        "en": "The token budget (the institution's monthly or the bot's daily publish gate budget) ran out before the publish gate finished; try again when it renews.",
    },
    "content_changed": {
        "tr": "Yayın kapısı sürerken botun içeriği ya da ayarları değişti; sonuç güncel botu ölçmediği için saklanmadı. Yeniden başlatın.",
        "en": "The bot's content or settings changed while the publish gate ran; the result did not measure the current bot and was not kept. Start it again.",
    },
    "provider_failed": {
        "tr": "Yayın kapısı sırasında yapay zekâ sağlayıcısına ulaşılamadı; sonuç ölçülemedi, daha sonra yeniden deneyin.",
        "en": "The AI provider could not be reached during the publish gate; nothing was measured, try again later.",
    },
    # The crawler's (#153).
    "domain_unverified": {
        "tr": "Alan adı doğrulanmış değil; tarama yapılmadı. Alan adını doğrulayıp yeniden deneyin.",
        "en": "The domain is not verified, so nothing was crawled. Verify the domain and try again.",
    },
    "site_unreachable": {
        "tr": "Siteye ulaşılamadı ya da site taramaya izin vermiyor (robots.txt); önceki içerik korunuyor.",
        "en": "The site could not be reached or does not allow crawling (robots.txt); earlier content is kept.",
    },
}


# Document quality warnings (ING-025), shown with the quality report of a processed document.
QUALITY_WARNINGS: dict[str, dict[Lang, str]] = {
    "pages_without_text": {
        "tr": "Bazı sayfalardan metin okunamadı; bu sayfalardaki bilgiler cevaplarda kullanılamaz.",
        "en": "No text could be read from some pages; their content cannot be used in answers.",
    },
    "table_detection_failed": {
        "tr": "Bazı tablolar ayrıştırılamadı; tablo içerikleri düz metin olarak alındı.",
        "en": "Some tables could not be parsed; their content was taken as plain text.",
    },
    "ocr_low_confidence": {
        "tr": "Taranmış bazı sayfalar düşük güvenle okundu; metinde okuma hataları olabilir.",
        "en": "Some scanned pages were read with low confidence; the text may contain reading errors.",
    },
    "ocr_incomplete": {
        "tr": "Taranmış sayfaların bir kısmı süre sınırı nedeniyle okunamadı; belgeyi bölüp parçaları ayrı yükleyin.",
        "en": "Some scanned pages could not be read within the time limit; split the document and upload the parts.",
    },
    "poorly_structured": {
        "tr": "Bu belge iyi yapılandırılmamış, cevaplar zayıf olabilir. Mümkünse başlıkları ve maddeleri belirgin, "
        "metin tabanlı (taranmamış) bir sürüm yükleyin.",
        "en": "This document is not well structured, so answers may be weak. If you can, upload a text-based "
        "(not scanned) version with clear headings and articles.",
    },
}


# Warnings on an added source (ING-054): it was stored, but the institution should look at it.
SOURCE_WARNINGS: dict[str, dict[Lang, str]] = {
    "personal_data": {
        "tr": "İçerikte T.C. kimlik numarası ya da IBAN gibi görünen bilgiler var. Kişisel veri yüklememeyi kabul ettiniz; "
        "gerekmiyorsa bu bilgileri çıkarıp yeniden yükleyin.",
        "en": "The content seems to include a Turkish ID number or an IBAN. You agreed not to upload personal data; "
        "if it is not needed, remove it and upload again.",
    },
}


# Answer-side texts the widget shows as they are (never markup).
ANSWER_TEXTS: dict[str, dict[Lang, str]] = {
    "refusal_low_relevance": {
        "tr": "Bu soruya kaynaklarımda bir cevap bulamadım.",
        "en": "I could not find an answer to this question in my sources.",
    },
    "search_only": {
        "tr": "Şu anda cevap oluşturamıyorum; ilgili kaynaklar:",
        "en": "I cannot write an answer right now; related sources:",
    },
    "refusal_grounding": {
        "tr": "Bu soruya kaynaklarıma dayanan güvenilir bir cevap oluşturamadım.",
        "en": "I could not write a reliable answer to this question from my sources.",
    },
    "refusal_contact": {"tr": "Bu konuda şuraya başvurabilirsiniz:", "en": "You can contact:"},
    "refusal_suggestions": {"tr": "Şunlara bakmak isteyebilirsiniz:", "en": "You may want to look at:"},
}


def answer_text(code: str, lang: Lang) -> str:
    return ANSWER_TEXTS[code][lang]


def source_warning(code: str, lang: Lang) -> str:
    return SOURCE_WARNINGS[code][lang]


def job_message(code: str, lang: Lang) -> str:
    return (JOB_MESSAGES.get(code) or JOB_MESSAGES["internal"])[lang]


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


# Problem details that carry a value: formatted only from the extension members a service set.
PROBLEM_DETAILS: dict[str, tuple[str, dict[Lang, str]]] = {
    "usage_limit_reached": (
        "resets_local",
        {
            "tr": "Soru hakkınız doldu; {value} itibarıyla yenilenir.",
            "en": "You have used all your questions; they renew at {value}.",
        },
    ),
}


def problem_detail(code: str, lang: Lang, extensions: dict[str, Any]) -> str | None:
    template = PROBLEM_DETAILS.get(code)
    if template is None or template[0] not in extensions:
        return None
    return template[1][lang].format(value=extensions[template[0]])


def problem_title(code: str, lang: Lang) -> str:
    titles = PROBLEM_TITLES.get(code) or PROBLEM_TITLES["internal"]
    return titles[lang]
