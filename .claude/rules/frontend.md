---
paths:
  - "panel/**"
  - "widget/**"
---

# Frontend kuralları (Spec 05)

- TypeScript `strict` (+ `noUncheckedIndexedAccess`); ESLint temiz; bağımlılıklar tam sürüm (`package.json`'da `^`/`~` yok, kapı `R-DEPS`) + `package-lock.json`.
- **XSS:** `dangerouslySetInnerHTML`, `innerHTML =`, `insertAdjacentHTML`, `document.write`, `eval`, `new Function` yasak; tek istisna `src/lib/safeHtml.ts` (widget'ta HTML ayrıştırmadan doğrudan DOM düğümü kurar; izinli öğeler SEC-026). Bot cevabı yalnız oradan render edilir.
- Tarayıcı iletişim kutuları (`alert/confirm/prompt`) yasak (API-061); yıkıcı işlemler adı yazarak onay.
- Kullanıcıya görünen her metin i18n dosyasında (TR + EN); gömülü metin yok.
- **Widget:** `widget.js` bağımlılıksız, < 10 KB gzip, tek global `window.Justbot`, Shadow DOM; sohbet arayüzü yalnız iframe'deki barındırılan sayfada; `postMessage`'ta iki yönlü `event.origin` tam eşleşme + şema doğrulaması (SEC-103).
- **Panel:** veri `@tanstack/react-query` (`queryFn` `signal` alır), formlar zod şemalı; yetkiyi arayüzde gizle ama asla buna güvenme (API-060).
- Erişilebilirlik WCAG 2.1 AA: klavye, odak yönetimi, `aria-live`, kontrast; axe-core denetimi (API-050).
- Arayüz değişikliği tarayıcıda sürülür ve PR'da raporlanır.
