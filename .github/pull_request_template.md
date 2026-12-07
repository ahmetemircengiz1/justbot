<!-- Bir PR = bir konu. Kurallar: skill pr-flow, Spec 00 §7. CI (PR review gate) bu bölümleri denetler. -->

## Why
<!-- ZORUNLU. Issue: #… — problem, neden şimdi, neden bu yol. Karşılanan gereksinim kimlikleri (ör. RAG-030, SEC-024). -->

## Değişiklik
<!-- Diff'in tek paragraf özeti. -->

## Risk
<!-- Etki alanı (veri, açık API, auth, maliyet) + nasıl geri alınır. -->

## Test
<!-- ZORUNLU. Ne koşuldu, ne gözlendi. Örn: verify_local: rule gate PASS, backend 212/212 -->

## Code review
<!-- ZORUNLU. /code-review seviyesi + bulgu sayısı + ne yapıldı. Örn: high: 2 findings, both fixed -->

## Property test
<!-- Girdi işleyen koda dokunduysa ZORUNLU: kapsayan property test dosyası (ör. backend/tests/test_property_api.py). Değilse bölümü sil. -->

## Security
<!-- `python scripts/security_surface.py --diff` çıktısındaki her sınıf için bir satır:
Security: <sınıf> — <kontrol edildi / bulgu ve çözümü> -->

## Live test
<!-- Prompt, retrieval, generation, guard, model konfigürasyonu değiştiyse ZORUNLU (CON-041):
canlı koşu metrikleri (ör. sadakat %96,1, ASR %0,7) ya da `atlandı (kullanıcı kararı)`. Değilse bölümü sil. -->

## DoD
- [ ] Gereksinim kimlikleri listelendi, kabul testleri yazıldı ve yeşil
- [ ] `python scripts/verify_local.py` yeşil (pre-push kancası)
- [ ] Şema değiştiyse migration (taze + mevcut DB denendi, downgrade var)
- [ ] Kullanıcıya dönük değişiklik `CHANGES.md` → `## Yayımlanmamış`
- [ ] Mimari/ürün kararıysa `docs/kararlar/` kaydı
- [ ] Spec ile çelişki yok (varsa spec bu PR'da güncellendi + karar kaydı)
