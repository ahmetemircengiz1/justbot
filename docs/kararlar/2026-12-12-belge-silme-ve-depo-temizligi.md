# Belge listesi, yeni sürüm, silme ve depo temizliği

- **Tarih:** 2026-12-12
- **Durum:** kabul edildi
- **İlgili:** Spec 05 Kaynaklar, ING-025, ARC-032, SEC-070; issue #45; önceki karar `2026-12-10-bot-yonetimi.md` (silme maddesi)

## Bağlam

Önceki karar, bot silmenin "bir `delete` işine dönüşmesini ve depodaki dosyaları da kaldırmasını" istiyordu. Ancak `jobs` satırı bota (ve sürüme) `ON DELETE CASCADE` ile bağlı. Botu ya da belgeyi silen bir iş, kendi satırını da siler; kirasını yazamaz, sonucunu bildiremez. Belge silme için de aynı sorun var. Ayrıca panelin belge listesine, kalite raporuna ve yeni sürüm yüklemeye ihtiyacı var.

## Karar

- **Silme bir iş değil, iki adım:**
  1. Satırlar tek işlemde kurum kilidi altında siliniyor: kaynak, belge, sürümler, chunk'lar, işler. Belge aramadan hemen çıkıyor ve `content_version` artıyor.
  2. Depodaki dosyalar işlemden sonra siliniyor. Bir dosya, bir satır onu hâlâ gösterebilirken asla silinmiyor.

  Silinemeyen dosyayı ve satırı hiç yazılmamış yüklemenin dosyasını **yetim taraması** kaldırıyor. Kabul maddesinin amacı (depodaki dosyaların da gitmesi) bu yolla sağlanıyor. `delete` iş türü, ileride geri alınabilir silme gerekirse diye kalıyor.
- **Yetim taraması:** worker saatte bir çalıştırıyor. 6 saatten eski ve kendi kurumunda hiçbir sürümün göstermediği her nesne siliniyor. Süre, yükleme zaman aşımının (300 sn) çok üstünde; yazılmakta olan bir yükleme taranmıyor. Her kurumun anahtarları kendi kiracı oturumunda denetleniyor.
- **Belge silme:** Owner ve Editor yapabiliyor; TOTP gerekmiyor. Bot silme Owner + TOTP + ad onayı olarak kalıyor. Yüklenen dosya ve not kendi kaynağıdır; kaynakla birlikte siliniyor. Çok belgeli bir kaynağın (ileride tarama bölümü) belgesi tek başına siliniyor. Denetim kaydı: `document.deleted`; bot silmede silinen dosya sayısı da yazılıyor.
- **Yeni sürüm:**
  - `POST …/documents/{doc}/versions`, dosya yüklemeyle aynı akışla ve kurallarla çalışıyor (rol, kota, hız, sniff, kişisel veri).
  - Tür belgeninkiyle aynı olmalı; notlar dosyayla güncellenemiyor (409 `version_type_mismatch`).
  - Aynı baytlar bu botta zaten varsa 409 `duplicate_document`.
  - Sürüm, işi indekslenince geçerli oluyor (`2026-12-12-ingest-hatti.md`).
  - Her sürüm yüklendiği dosya adını saklıyor (migration 012). Belgenin gösterilen ve indirmede kullanılan adı, sürüm geçerli olunca onunkine geçiyor; böylece ad her zaman sunulan baytlara ait.
- **Liste ve ayrıntı:** her üye görebiliyor. Gösterilenler: kaynak durumu, geçerli ve en son sürüm, aranabilir ve incelemede bekleyen parça sayısı. Ayrıntıda ayrıca sürümler (en çok 50) ve her sürümün kalite raporu var: sayılar, OCR oranı, uyarılar çağıranın dilinde, yeniden yapılandırma önerisi, kişisel veri uyarısı, hata kodu.

## Alternatifler

- **`jobs.bot_id` FK'sini `SET NULL` yapıp silmeyi işe taşımak:** iş satırı kalırdı. Ancak işin kurum dışında kalmaması için yeni kısıtlar ve migration gerekir. Kazanç küçük, çünkü silme zaten hızlı ve tek işlem. Reddedildi.
- **Dosyaları işlemden önce silmek:** işlem geri alınırsa satır, var olmayan dosyayı gösterirdi. Reddedildi.

## Sonuçlar

- Çok büyük bir botun silinmesi tek işlemde birkaç saniye sürebilir. Gerekirse sonraki adım parça parça silmedir.
- Nesne deposu portu `stale_keys` yöntemiyle genişledi; yerel ve sahte depo bunu uyguluyor.
