# OCR (Tesseract) ve belge kalite raporu

- **Tarih:** 2026-12-12
- **Durum:** kabul edildi
- **İlgili:** Spec 02 ING-021, ING-025, ING-012; issue #40; önceki karar 2026-12-12-pdf-ayristirma

## Bağlam

Metin katmanı olmayan ya da zayıf (<50 harf/rakam) PDF sayfaları OCR'a gitmeli (ING-021); her belge için kalite raporu üretilmeli (ING-025). OCR pahalı (sayfa başına saniyeler) ve iş başına süre sınırı 120 sn (ING-012).

## Karar

- **Motor:** Debian bookworm paketleri `tesseract-ocr=5.3.0-2` + `tur`/`eng`/`osd` modelleri (Apache-2.0), sürümleri sabit; sandbox runtime imajında. Ayrıştırma sürecinin alt süreci olarak çalışır: aynı oturum (zaman aşımında birlikte öldürülür), aynı rlimit'ler, boş ortam, işin özel geçici dizini.
- **Görüntü:** sayfa PDFium ile gri tonlu, 300 dpi işlenir; 25 milyon pikseli aşacak dev sayfa kutuları ölçeklenir (A4 ≈ 8,7 M). Geçici PNG işten sonra silinir.
- **Metin katmanı mı OCR mı:** OCR, zayıf katmandan en az 25 harf/rakam fazla okursa katmanın yerine geçer. Kapak ya da imza satırı gibi kısa ama gerçek bir katman kesindir, aynı sayfanın OCR'ı değildir.
- **İşaretleme:** OCR'lı sayfanın blokları `attrs.ocr = true` ve `attrs.ocr_confidence` taşır (kelime uzunluğuyla ağırlıklı ortalama Tesseract güveni, 0–100). Güveni 60'ın altındaki sayfa düşük güvenli sayılır.
- **Hatalar:** Tesseract yoksa ya da hata koduyla çıkarsa iş `ocr_failed` olur; taranmış sayfalar asla sessizce atlanmaz. Belgede hiç metin kalmamışsa ve en az bir sayfada OCR denenmişse `ocr_failed`, hiç denenmemişse `empty_document`.
- **Kalite raporu (`meta`):** `pages`, `ocr_pages`, `ocr_low_confidence_pages`, `tables`, `articles` (`MADDE n`/`Article n` ile başlayan, tablo olmayan bloklar) ve `warnings`.
  - Uyarılar sabit bir listeden gelir: `pages_without_text`, `table_detection_failed`, `ocr_low_confidence`, `poorly_structured`. Bilinmeyen uyarı iki tarafın şemasında da reddedilir.
  - `poorly_structured` (panelin "iyi yapılandırılmamış belge" önerisi) şu durumlardan biri varsa verilir:
    - sayfaların yarısından fazlası taranmış;
    - metinsiz sayfa kalmış;
    - düşük güvenli OCR var;
    - en az 10 bloklu belgede ne başlık ne madde var.
  - Worker tarafında `quality_report()` bunu `document_versions.quality` biçimine çevirir (`ocr_ratio`, `suggest_restructure`); uyarıların TR/EN metni `QUALITY_WARNINGS`'te. Kaydetme #45'te.
- **Testler:** gerçek Tesseract testleri parser test imajında koşar (`docker build --target test parser`; runtime + test araçları + yalnız testte DejaVu fontu). CI parser işi artık bu imajda çalışıyor ve `PARSER_REQUIRE_OCR=1` ile Tesseract eksikse kırmızı oluyor. Tesseract'sız geliştirme makinesinde (Windows) OCR "hiçbir şey okumayan" bir taklitle değiştirilir, `ocr` işaretli testler atlanır. Taranmış sentetik Türkçe belgenin OCR çıktısı snapshot olarak saklanır (Tesseract sürüm değişikliği burada görünür).

## Alternatifler

- **pytesseract:** yalnız bir `subprocess` sarmalayıcısı; ek bağımlılığa değmez.
- **OCR'ı süre bütçesiyle yarıda kesip kısmi sonuç vermek:** belgenin bir kısmı sessizce eksik kalır; reddedildi. Süre aşılırsa iş `parse_timeout` ile biter, mesaj belgeyi bölmeyi önerir.
- **Her zayıf sayfada OCR'ı katmanın yerine koymak:** kısa ama kesin metni OCR hatalarıyla değiştirir; reddedildi.

## Sonuçlar

- **Ölçüm (CONFIRMED):** her sayfası tam dolu 10 taranmış A4 (300 dpi), parser test imajında `--cpus 1`, `run_child("pdf", data, Limits(), "/tmp")`: 36,0 sn (sayfa başına 3,6 sn), alt süreçlerin tepe RSS'i 131,5 MiB.
- **Kapasite:** 120 sn'de yoğun metinli yaklaşık 30 taranmış sayfa işlenir. Daha uzun taranmış belge `parse_timeout` alır. Taranmış belgesi çok olan kurumlar için `PARSER_TIMEOUT_SECONDS` yükseltilebilir (eşik değişikliği karar kaydıyla). Deploy hedefinde (OPEN-1) yeniden ölçülmeli.
- **Görüntü boyutu:** sandbox imajı Tesseract ile büyüdü (birkaç on MB).
