# Nesne deposu: port ve yerel birim adaptörü

- **Tarih:** 2026-12-10
- **Durum:** Kabul
- **İlgili:** SEC-070, SEC-110, SEC-111, OPS-050, ARC-001; issue #34

## Bağlam
Yüklenen belgeler (PDF, DOCX…) veritabanına değil, ayrı bir depoya yazılmalı (SEC-070). Barındırma kararı (OPEN-1) henüz yok; S3 uyumlu bir hizmetin olup olmayacağı bilinmiyor. Kod depoya bağımlı olmamalı.

## Karar
- **Port:** `ObjectStore` (`put` akışla, `get` akışla, `delete`, `exists`). Her işlem hangi kurum için yapıldığını söyler; anahtarın öneki o kurum değilse depoya dokunulmadan reddedilir.
- **Anahtar:** yalnız sunucu üretir: `<kurum uuid>/<32 hex>` (rastgele, 128 bit). Kullanıcının dosya adı yalnız veritabanında görüntü bilgisi; yolun parçası olmaz. Anahtar katı bir desenle doğrulanır, bu yüzden `..`, mutlak yol, sürücü harfi, ters bölü ya da NUL içeremez.
- **Yazma:**
  - akışla; boyut sınırı okurken uygulanır, aşılınca hiçbir şey kalmaz;
  - boyut ve SHA-256 yazarken hesaplanır;
  - geçici dosyaya yazılır, `fsync` edilir, sonra hard link ile atomik olarak yerine konur;
  - var olan nesnenin üzerine asla yazılmaz (eşzamanlı yazanlar dahil).
- **v1 adaptörü (`LocalObjectStore`):** ayrı bir Docker birimi (`objects`, `/var/lib/justbot/objects`). api ve worker kök dosya sistemi salt okunur kalır; bu birim tek yazılabilir yoldur (`/tmp` dışında). Dizinler `0700`, dosyalar `0600`, sahibi çalışma kullanıcısı (10001).
- **Sembolik bağ yok:** kurum dizini gerçek dizin olmalı. Dosyalar `O_NOFOLLOW` ile açılıyor (platformda varsa). Açılan dosyanın kimliği (`st_dev`, `st_ino`), açmadan önceki `lstat` ile karşılaştırılıyor. Böylece bağ izlenmiyor, kontrol ile açma arasındaki değiş tokuş da yakalanıyor.
- **Okuma:** `get` beklendiğinde anahtar, kurum, nesnenin varlığı ve bağ kontrolü yapılır; hata varsa yanıt başlıkları gönderilmeden çıkar (indirme ucu 404 verebilir). Dosya akış okunurken açılır, okunmayan ya da yarıda bırakılan akış dosya tanıtıcısı tutmaz.
- **İptal:** istek iptal edilince (istemci koptu, zaman aşımı) dosya tanıtıcısı yine kapanır, yarım `.part-*` dosyası silinir. Çökme gibi durumlarda kalan `.part-*` dosyaları başlangıçta 1 saatten eskiyse temizlenir.
- **Yapılandırma hatası:** `OBJECT_STORE_ROOT` verilmiş ama gerçek bir dizin değilse uygulama başlamaz (yol hata mesajında yer almaz). Sessizce yüklemesiz çalışmak yerine açık hata seçildi.
- **Testler:** bellek içi `FakeObjectStore` aynı kuralları uyguluyor. `OBJECT_STORE_ROOT` yoksa local/test'te sahte depo kullanılıyor, başka ortamlarda depo yok ve yükleme uçları 503 veriyor.

## Alternatifler
- *MinIO:* AGPLv3 lisanslı; SEC-111 lisans kuralı AGPL/GPL/SSPL'yi yasaklıyor. Ayrıca bir servis daha işletmek gerekiyor.
- *Dosyaları Postgres'te (`bytea`/large object) tutmak:* yedekleri ve WAL'ı şişiriyor, akışla okuma zor; ayrıca parser-sandbox'a dosya verirken veritabanını araya sokuyor.
- *Doğrudan S3 adaptörü:* barındırma kararı yokken erken. Port sayesinde S3 uyumlu adaptör M11'de eklenecek (istemci tarafı şifreleme ve yaşam döngüsüyle birlikte).

## Sonuçlar
- **OPS-050:** `objects` birimi veritabanıyla aynı yedek politikasına girmeli (istemci tarafı şifreli, farklı lokasyon). M11 yedek işinin kapsamında.
- Dosya silme: bot silme dosyaları da kaldıran bir işe dönüşecek (#45).
- SEC-072 (indirme başlıkları) dosya yükleme uçlarıyla birlikte #36'da.
