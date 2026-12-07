---
paths:
  - "backend/**"
  - "parser/**"
  - "reranker/**"
  - "eval/**"
  - "panel/src/**"
  - "widget/src/**"
  - "scripts/**"
---

# Test kuralları (CON-030…033, CON-040…042)

**Sertlik:** davranış değişip test gelmeyen PR hazır değildir. Testi susturarak yeşile boyamak yasak. Push'tan önce dokunulan alanın suite'i yerelde yeşil (`scripts/verify_local.py`, pre-push kancası).

## Matris

| Değişiklik | Zorunlu |
|---|---|
| Saf mantık (chunker, normalizer, maskeleyici, skor) | unit |
| Yeni route | integration (gerçek Postgres, `httpx.AsyncClient` + `ASGITransport`) |
| Auth/yetki/kiracı | integration, token round-trip; **JWT/oturum doğrulaması mock'lanmaz** |
| Model + migration | integration (taze DB `alembic upgrade head` + mevcut DB) |
| Bugfix | düzeltme olmadan kırılan regresyon testi |
| Arayüz mantığı | vitest (+ testing-library) |
| **Kullanıcı girdisi alan uç / parser / doğrulayıcı** | **property test** (Hypothesis; frontend fast-check) |

## Property test (CON-031)
- `backend/tests/test_property_api.py` OpenAPI şemasındaki her uca Hypothesis ile istek üretir: 500 yok, istisna kaçmıyor. Yeni uç kendiliğinden girer.
- Girdi işleyen her yardımcı: `test_property_<konu>.py`. Tipik özellikler: hiçbir girdi belgelenmemiş istisnaya yol açmaz; idempotentlik (normalize, maskeleme); gidiş-dönüş; kapsama (chunk birleşimi kaynak metni kaybetmez).
- Profil: varsayılan `ci` (derandomize, az örnek); derin arama `HYPOTHESIS_PROFILE=deep` yerelde. Bulunan karşı örnek `@example(...)` ile sabitlenir.

## Sağlayıcılar ve canlı testler
- LLM, embedding, reranker, mailer, captcha testlerde **`Fake*` sağlayıcı** ile (ARC-001). Test sırasında soket seviyesinde dış ağ kapalı.
- Gerçek sağlayıcıya giden test `@pytest.mark.live` — varsayılan koşumdan hariç (`-m "not live"`), **hiçbir otomasyonda koşmaz**. Koşmadan önce kullanıcıya sorulur (skill `eval-run`).

## Düzen
- `backend/tests/test_<konu>.py` düz; DB gerektiren `@pytest.mark.db`; her test kendi transaction'ında, sonunda geri alınır.
- Test kimlik bağı: dosya/test, kapsadığı gereksinimi `# covers: SEC-014` ile yazar.
- Birim testte `app.main` import edilmez; log satırına veya duvar saatine assert edilmez (saat için freeze kullan).
- Gerçek kullanıcı verisi, gerçek anahtar, prod snapshot'ı yok; yalnız sentetik ve açık YTÜ belgeleri.
