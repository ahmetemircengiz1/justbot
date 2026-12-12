# Ingest hattı: aşamalar, indeksleme ve sürüm geçişi

- **Tarih:** 2026-12-12
- **Durum:** kabul edildi
- **İlgili:** Spec 01 §7 (Belge yükleme akışı), ARC-010, ARC-011, ARC-023, ARC-032, ING-001, ING-025, ING-041, ING-053, ING-054; issue #45

## Bağlam

Yükleme, sniff, sandbox, normalizasyon, chunking, enjeksiyon taraması ve embedding parça parça yazıldı (#36–#44), ama hiçbiri iş hattına bağlı değildi. Bir `ingest` işinin bu parçaları sırayla çalıştırması, sonucu aranabilir chunk'lar olarak yazması ve hata durumunda doğru kodla bitmesi gerekiyor. Aynı belgenin yeni sürümü geldiğinde eskisi, aramada boşluk bırakmadan çekilmeli.

## Karar

- **Aşamalar** (`services/content/ingest.py`, `IngestPipeline`). Her aşama işin bir durumunun işleyicisidir:
  - **sniffing:** dosya sürümün anahtarıyla kurum altında okunuyor (en çok `PARSER_MAX_INPUT_BYTES`). DOCX için arşivin tamamı açılarak denetleniyor (`inspect_docx`).
  - **parsing:** sandbox. Kalite raporu ve PDF/DOCX için kişisel veri uyarısı (TCKN/IBAN) hemen sürüme yazılıyor; sonraki aşama düşse de panelde görünüyor.
  - **chunking:** bot ayarı `chunking_strategy` (`structured` | `fixed`, varsayılan `structured`). Metin yoksa `empty_document`.
  - **scanning:** enjeksiyon taraması. İşaretli chunk varsa iş `injection_flagged` uyarısıyla bitiyor.
  - **embedding:** saklı vektörler yeniden kullanılıyor. Sorgu işlemi sağlayıcı çağrısından önce kapanıyor; bağlantı dış bekleme boyunca tutulmuyor.
  - **indexing:** tek işlem.
- **Aşamalar arası veri:** `StageContext.data`, yalnız o koşu boyunca bellekte tutuluyor. Yeniden deneme yolu baştan başlattığı için ara sonuç saklanmıyor. Aşamalar idempotent; indeksleme sürümün chunk'larını silip yeniden yazıyor.
- **İndeksleme işlemi:**
  - Belge ve kaynak satırları kilitleniyor.
  - Sürümün chunk'ları yeniden yazılıyor.
  - Bekleyen kaynak `active` oluyor; kapatılmış kaynak kapalı kalıyor.
  - Botun `content_version`'ı artıyor (ARC-032).
  - Sürüm `ready` oluyor.
- **Sürüm geçişi:**
  - Bu sürüm, belgenin geçerli sürümü yoksa ya da geçerli sürüm daha eskiyse geçerli oluyor.
  - Geçerli olunca belgenin diğer sürümlerinin chunk'ları aynı işlemde pasifleşiyor. Arama hiçbir an iki sürümü birlikte ya da hiçbir sürümü görmüyor.
  - Geç kalmış eski bir sürümün işi belgeyi geri alamıyor.
- **Aranabilirlik kuralı** (`searchable`):
  - inceleme `none` ya da `approved`;
  - kaynak `active`;
  - geçerli sürüm;
  - süresi dolmamış ya da sabitlenmiş;
  - embed edilmiş.

  İnceleme kuyruğundaki onay aynı fonksiyonu kullanıyor; iki yerde ayrı kural yok.
- **Hata kancası:** iş runner'ı, iş kalıcı olarak düştüğünde `on_failed` çağırıyor. Üç yol var: aşamanın `JobFailure`'ı, tükenen yeniden denemeler, çöken worker'ların tükettiği claim'ler. Hat sürümü aynı kodla `failed` yapıyor. `ready` olmuş bir sürüm sonraki bir başarısız koşuyla geri düşmüyor. Kanca hata verirse iş sonucu değişmiyor (yalnız log).
- **Worker:** başlangıçta dış istemci açılıyor ve `stage_handlers` hattı kuruyor. Nesne deposu ya da embedding sağlayıcısı yoksa ingest işleri `internal` ile düşüyor; worker yine de açılıyor.

## Alternatifler

- **Ara sonuçları (ayrıştırılmış bloklar, chunk'lar) veritabanında ya da depoda saklamak:** yeniden denemede baştan ayrıştırmayı önlerdi. Ancak ek tablo ve temizlik getirir. Yeniden deneme seyrek ve sandbox süresi sınırlı olduğu için reddedildi.
- **Sürüm geçişini ayrı bir işte yapmak:** iki işlem arasında arama eski ve yeni sürümü birlikte görebilirdi. Reddedildi.
- **Sürüm hatasını DB tetikleyicisiyle yazmak:** iş tablosu, içerik tablosunun durumunu bilmek zorunda kalırdı. Kanca daha açık.

## Sonuçlar

- Sahte ayrıştırıcı ve sağlayıcılarla uçtan uca test var: yükleme, iş, aranabilir chunk'lar ve Türkçe tam metin araması.
- Belge listesi, kalite raporu ucu, yeniden yükleme, belge ve bot silme işi ve yetim dosya taraması #45'in ikinci PR'ında.
