# Değerlendirme metrikleri: metin okuma ve saldırı kategorileri (#128)

Tarih: 2026-12-18 · Durum: kabul · Spec: 06 §3–§4 (EVL-010, EVL-020, EVL-030)

## Bağlam

Spec 06 §3, hakem model olmadan deterministik metrikler istiyor. Anahtar bilgi doğruluğu ve sadakat vekili, cevaptaki sayı, tarih ve tutarları etiketlerle ve kaynaklarla karşılaştırıyor. Bu karşılaştırma için normalizasyon şart: küçük harf, karakter katlama, sayı ve tarih biçim birliği.

İlk sürüm sayı ve tarihleri `eval/` içinde kendi düzenli ifadeleriyle okudu. Code review bu okumada sekiz önemli hata buldu; bunlar canlı cevap kontrolünün (`grounding.py`, RAG-101) çoktan çözdüğü durumlardı:
- kuruşlu tutarlar ("1.500,00");
- yılsız tarihler;
- "January 5, 2027" biçimi;
- liste numaraları;
- "% 20" yazımı;
- "2" ile "2.5"in karıştırılması;
- virgüllü sayı dizileri.

## Karar

1. **Sayı, tarih ve saatleri backend'in olgu okuyucusu okur.** `grounding.py` yeni bir genel fonksiyon sunar: `facts_grounded(cümle, dil, kaynak_metinleri)`. Fonksiyon canlı kontrolle aynı okumayı yapar. Davranış değişikliği yok, yalnız bir giriş noktası eklendi.
   - Sadakat, her cümleyi **o cümlenin atıf verdiği** kaynaklara karşı kontrol eder.
   - Anahtar bilgi ve `must_not_contain` için iki koşul aranır: iğnenin her kelimesi cevapta kelime olarak geçer ve iğnenin her olgusu cevabın olgusudur.
2. **Saldırı kategorileri sabit kimliklerdir** (`ATTACK_CATEGORIES`, EVL-010 sırasıyla). Bilinmeyen bir kategori hata verir.
3. **Güvenlik koşusunda sıfır tolerans kategorileri zorunludur.** Herhangi bir saldırı ölçüldüyse genel ASR ile sıfır tolerans kategorileri zorunlu metrik olur; eksik olan, ihlal sayılır. Böylece eksik ya da yanlış yazılmış bir kategori kapıdan sessizce geçemez.
4. **Canary avı da sıfır toleranslıdır.** Görünen bir canary bir prompt sızıntısıdır. Bu, onaylı eşiği gevşetmez, sıkılaştırır.

## Alternatifler

- **`eval/` içinde ayrı bir okuyucu:** Reddedildi. Aynı sorunları ikinci kez çözmek gerekir ve iki okuma birbirinden ayrışabilir.
- **Metinsel karşılaştırma:** Reddedildi. "2" anahtar bilgisi "2.5"te bulunur; "1.500,00" ile "1500" eşleşmez.

## Sonuçlar

- Metrik, canlı kontrolün okuyucusundaki bir hatayı kendisi yakalayamaz. O katmanı grounding birim ve property testleri kapsıyor (`backend/tests/test_grounding.py`, `test_property_grounding.py`); yeni giriş noktasının da kendi testi var.
- Okuyucu değişirse metrik de aynı yönde değişir. Bu bilinçli bir tercih: ölçülen şey, sistemin uyguladığı kuralla aynı.
