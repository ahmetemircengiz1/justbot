# OCR (Tesseract) ve belge kalite raporu

- **Tarih:** 2026-12-12
- **Durum:** kabul edildi
- **İlgili:** Spec 02 ING-021, ING-025, ING-012; issue #40; önceki karar 2026-12-12-pdf-ayristirma

## Bağlam

Metin katmanı olmayan ya da zayıf (<50 harf/rakam) PDF sayfaları OCR'a gitmeli (ING-021); her belge için kalite raporu üretilmeli (ING-025). OCR pahalı (sayfa başına saniyeler) ve iş başına süre sınırı 120 sn (ING-012).

## Karar

- **Motor:** Debian bookworm paketleri `tesseract-ocr=5.3.0-2` + `tur`/`eng`/`osd` modelleri (Apache-2.0), sürümleri sabit; sandbox runtime imajında. Ayrıştırma sürecinin alt süreci olarak çalışır: aynı oturum (zaman aşımında birlikte öldürülür), aynı rlimit'ler, boş ortam, işin özel geçici dizini.
- **Görüntü:** sayfa PDFium ile gri tonlu, 300 dpi işlenir; 25 milyon pikseli aşacak dev sayfa kutuları ölçeklenir (A4 ≈ 8,7 M). Geçici PNG işten sonra silinir.
- **Hangi sayfa OCR'a gider:** metin katmanı zayıf olup bir şey çizen sayfa. Hiç nesnesi olmayan (boş) sayfa OCR'a gitmez ve uyarı üretmez. Üzerinde tablo bulunan sayfa da gitmez: tablo gerçek bir metin katmanı demektir ve OCR onu düz metne çevirirdi.
- **Metin katmanı mı OCR mı:** OCR, zayıf katmandan en az 25 harf/rakam fazla okursa katmanın yerine geçer. Kapak ya da imza satırı gibi kısa ama gerçek bir katman kesindir, aynı sayfanın OCR'ı değildir.
- **İşaretleme:** OCR'lı sayfanın blokları `attrs.ocr = true` ve `attrs.ocr_confidence` taşır (kelime uzunluğuyla ağırlıklı ortalama Tesseract güveni, 0–100). Güveni 60'ın altındaki sayfa düşük güvenli sayılır.
- **Hatalar:**
  - Tesseract hiç yoksa iş `ocr_failed` olur: bozuk imaj yüzünden taranmış sayfalar sessizce atlanmaz.
  - Motor tek bir sayfada hata koduyla çıkarsa ya da bir sınır onu öldürürse yalnız o sayfa kaybolur. Boş kalan sayfa `pages_without_text` uyarısıyla raporlanır, diğer sayfalar kullanılır.
  - Belgede hiç metin kalmamışsa: en az bir sayfada OCR denenmişse `ocr_failed`, denenmemişse `empty_document`.
- **Süre bütçesi:** runner çocuğa `PARSER_OCR_BUDGET_SECONDS` = iş süresinin %80'i (120 sn → 96 sn) verir. Bütçe dolunca kalan sayfalar OCR'lanmaz, sürmekte olan Tesseract öldürülür. Belge okunan kısmıyla döner ve `ocr_incomplete` uyarısı alır (panel: "belgeyi bölüp parçaları ayrı yükleyin"). Kalan %20 düzen çıkarma ve çıktı içindir.
- **Kalite raporu (`meta`):** `pages`, `ocr_pages`, `ocr_low_confidence_pages`, `tables`, `articles` (`MADDE n`/`Article n` ile başlayan, tablo olmayan bloklar) ve `warnings`.
  - Uyarılar sabit bir listeden gelir: `pages_without_text`, `table_detection_failed`, `ocr_low_confidence`, `ocr_incomplete`, `poorly_structured`. Bilinmeyen uyarı iki tarafın şemasında da reddedilir.
  - `pages_without_text` yalnız bir şey çizip OCR'dan sonra da metinsiz kalan sayfalar içindir.
  - `poorly_structured` (panelin "iyi yapılandırılmamış belge" önerisi) şu durumlardan biri varsa verilir:
    - sayfaların yarısından fazlası taranmış ya da okunamamış (tek bir boş/okunamayan sayfa yetmez);
    - düşük güvenli OCR var;
    - sayfalı bir belgede en az 10 blok var ama ne başlık ne madde var. TXT/MD'de (sayfa yok) bu kural uygulanmaz; yapı algılayan TXT/MD ayrıştırıcısı #41'de.
  - Worker tarafında `quality_report()` bunu `document_versions.quality` biçimine çevirir (`ocr_ratio`, `suggest_restructure`); uyarıların TR/EN metni `QUALITY_WARNINGS`'te. Kaydetme #45'te.
- **Testler:** gerçek Tesseract testleri parser test imajında koşar (`docker build --target test parser`; runtime + test araçları + yalnız testte DejaVu fontu). CI parser işi artık bu imajda çalışıyor ve `PARSER_REQUIRE_OCR=1` ile Tesseract eksikse kırmızı oluyor. Tesseract'sız geliştirme makinesinde (Windows) OCR "hiçbir şey okumayan" bir taklitle değiştirilir, `ocr` işaretli testler atlanır. Taranmış sentetik Türkçe belgenin OCR çıktısı snapshot olarak saklanır (Tesseract sürüm değişikliği burada görünür).

## Alternatifler

- **pytesseract:** yalnız bir `subprocess` sarmalayıcısı; ek bağımlılığa değmez.
- **Süre aşılınca tüm işi `parse_timeout` ile düşürmek:** 60 sayfalık taranmış bir yönerge, sayfaların çoğu okunabilecekken tümden kaybolurdu; reddedildi. Kısmi sonuç sessiz değildir: `ocr_incomplete` panelde görünür.
- **Tek sayfadaki motor hatasında tüm belgeyi düşürmek:** tek bir bozuk kapak görseli 39 iyi sayfayı kaybettirirdi; reddedildi.
- **Her zayıf sayfada OCR'ı katmanın yerine koymak:** kısa ama kesin metni OCR hatalarıyla değiştirir; reddedildi.

## Sonuçlar

- **Ölçüm (CONFIRMED):** her sayfası tam dolu 10 taranmış A4 (300 dpi), parser test imajında `--cpus 1`, `run_child("pdf", data, Limits(), "/tmp")`: 36,0 sn (sayfa başına 3,6 sn), alt süreçlerin tepe RSS'i 131,5 MiB.
- **Kapasite:** 96 sn'lik bütçede yoğun metinli yaklaşık 25 taranmış sayfa okunur. Daha uzun taranmış belge okunan kısmıyla ve `ocr_incomplete` uyarısıyla döner. Taranmış belgesi çok olan kurumlar için `PARSER_TIMEOUT_SECONDS` yükseltilebilir (eşik değişikliği karar kaydıyla). Deploy hedefinde (OPEN-1) yeniden ölçülmeli.
- **Görüntü boyutu:** sandbox imajı Tesseract ile büyüdü (birkaç on MB).
