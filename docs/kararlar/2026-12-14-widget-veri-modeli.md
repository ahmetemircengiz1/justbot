# Widget veri modeli, `pk_` anahtarı ve herkese açık config

- **Tarih:** 2026-12-14
- **Durum:** Kabul edildi
- **Issue:** #93
- **Gereksinimler:** Spec 01 §5 (`widgets`), SEC-090, SEC-092, SEC-064, SEC-060, API-051, API-061, Spec 05 §3

## Bağlam

M6'nın ilk parçası. Sohbet kapısının oturum ucu (#94), SSE ucu (#95) ve barındırılan sayfa (#97) bir widget kaydına dayanıyor. Bu kayıt şunları tutmalı: izinli gömme origin'leri, tema, soru hakkı, sunduğu botlar ve publishable anahtar (`pk_`). Spec 05'teki panel uç tablosunda widget uçları yoktu. Rol matrisi (Spec 04 §7.4, "Widget ve pk_ yönetimi") bu işi Owner ve Editor'a veriyor.

## Karar

1. **Tablolar** (migration 017):
   - `widgets`: kiracı tablosu, RLS zorunlu.
   - `widget_bots` (sıra ile, en çok 10 bot): bileşik yabancı anahtarla yalnız aynı kurumun botları bağlanabiliyor.
   - `conversations.widget_id` artık yabancı anahtar. Widget silinince konuşmalar kalıyor (kurumun kaydı), yalnız bağ siliniyor (`SET NULL (widget_id)`).
2. **`pk_` anahtarı:**
   - Biçim `pk_live_` (prod) ya da `pk_test_` (diğer ortamlar), ardından 24 base62 karakter ve 4 karakter sağlama (CRC32). Biçimi ya da sağlaması bozuk anahtar veritabanına sorulmadan reddediliyor.
   - Saklanan değer `KEY_PEPPER`'dan türetilen anahtarla HMAC-SHA256; görünen yalnız ilk 12 karakter.
   - Düz anahtar yalnız oluşturma ve döndürme cevabında bir kez görünüyor; okumada, logda ve denetim kaydında yok.
   - Döndürmede eski anahtar hemen geçersiz oluyor. `pk_` sayfaya gömülü bir değer; döndürme kötüye kullanım sonrası değiştirme için. 24 saatlik geçiş yalnız `sk_` için (SEC-091).
3. **Alanlar tek kanonik biçimde saklanıyor**, çünkü oturum kapısı gömen origin'i bayt bayt karşılaştıracak ve sayfa `frame-ancestors`'a yazacak:
   - **Origin:** yalnız `şema://host[:port]`. Host küçük harfe çevriliyor; IDN punycode olarak saklanıyor; varsayılan port atılıyor.
     - Yol, sorgu, parça, kimlik bilgisi ve joker reddediliyor.
     - Yalnız https; `http://localhost` ve `http://127.0.0.1` yalnız yerel ve test ortamında kabul ediliyor.
     - En çok 20 origin; kanonik biçimde tekrar edenler reddediliyor.
   - **Aydınlatma bağlantısı:** yalnız https, kimlik bilgisiz.
   - **Tema ana rengi:** beyaza karşı en az 4,5:1 kontrast (WCAG AA). Sayfa bu rengin üstüne beyaz metin yazıyor ve rengi beyaz zeminde metin olarak kullanıyor.
     - Hem beyaz hem siyaha karşı denemek denetimi boşa düşürürdü: her renk ikisinden birine karşı 4,5:1'i geçiyor.
   - **Soru hakkı:** platform üst sınırlarının altında (SEC-060). Bot ayarındaki anahtarlarla aynı adla saklanıyor.
   - Logo yüklemesi M7'ye kaldı. Sayfa CSP'si (`img-src 'self' data:`) dış görsele izin vermiyor.
4. **Herkese açık config ucu (`GET /v1/widget/{widget_id}/config`):**
   - Dönenler: tema, diller, bot kartları (en çok 3 örnek soru) ve aydınlatma bağlantısı.
   - Dönmeyenler: origin, anahtar, limit ve iç kimlikler.
   - Yalnız **yayında** botlar, widget'taki sırayla listeleniyor.
   - Bilinmeyen, kapalı ya da askıdaki kurumun widget'ı aynı 404'ü alıyor.
   - Cevap 60 sn önbelleklenebilir. Uç IP başına dakikada 1.200 istekle sınırlı (bkz. Ek inceleme 2) (`WIDGET_CONFIG_IP_LIMIT_PER_MINUTE`).
5. **Herkese açık aramalar:** iki `SECURITY DEFINER` fonksiyon var:
   - `widget_lookup_public` (config ucu);
   - `widget_lookup_key` (#94'ün oturum ucu).

   İkisi de yalnız etkin widget'ı ve etkin kurumu döndürüyor. Sahip rolüne yalnız etkin satırları okuyan dar politikalar eklendi.
6. **"Her zaman sor" modu:** `human_check_mode` sütunu var ama panelden değişmiyor. Bunu platform yöneticisi değiştiriyor (SEC-064); yönetici ucu #94'te.

## Alternatifler

- **`pk_` düz ya da yalnız SHA-256 ile saklamak:** reddedildi. Veritabanı sızıntısında anahtarlar doğrudan kullanılabilirdi (SEC-090).
- **Origin'i serbest metin saklayıp karşılaştırmada normalize etmek:** reddedildi. İki ayrı normalizasyon yeri, eşleşme açığı doğurur.
- **Taslak botları config'de göstermek:** reddedildi. Yayın kapısından (M8) geçmemiş bot herkese açılmamalı.

## Sonuçlar

- Demo için en az bir botun "yayında" olması gerekiyor. Yayın kapısı M8'de; o zamana kadar durum M7 panelinde ya da yönetici işlemiyle değişecek.
- #94 gömen origin'i `allowed_origins` ile tam eşleşmeyle karşılaştıracak; doğrudan erişimi `direct_access` ile açacak.

## Ek inceleme 1

İlk tur 1 bulgu verdi, düzeltildi.

- **Kısmi PATCH:** yalnız bir tema anahtarı (ör. `position`) ya da tek bir soru hakkı alanı gönderilince, gönderilmeyen alanlar varsayılana dönüyordu. Artık yalnız gönderilen anahtarlar kayıtlı değerin üstüne birleştiriliyor. `usage_limit` içinde açıkça `null` gönderilen alan platform varsayılanına dönüyor.
- **Mutasyon denetimi:** yazma içinde rolün yeniden okunmasını kaldıran mutant, eldeki testlerle ölmemişti. Rolü düşürülmüş bir Editor'ın dört yazma işlemini (oluşturma, düzenleme, döndürme, silme) denetleyen test eklendi; mutant artık ölüyor.
- **Eşdeğer mutantlar:**
  - Yabancı bot filtresini kaldırmak: RLS zaten başka kurumun botunu göstermiyor.
  - Origin'deki `*` ve `\` ön denetimini kaldırmak: host denetimi bunları da reddediyor; ön denetim savunma katmanı olarak kaldı.

## Ek inceleme 2

İkinci tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Config ucu kampüs NAT'ında 429 verebilirdi.** Gömen sitenin her sayfa görüntülemesi config'i okuyor. Bir kampüsün trafiği de birkaç NAT adresinden çıkıyor. Varsayılan sınır IP başına dakikada 1.200'e çıkarıldı; bu sınır yoğun bir kampüsü değil, seli durduruyor. Asıl yükü önde paylaşılan bir önbellek (Caddy/CDN, M11) taşıyacak.
2. **Düşürülen üst sınırın üstünde kalmış eski soru hakkı her PATCH'i reddediyordu.** Kayıtlı değer artık güncel üst sınıra kırpılıyor; soru hakkı zaten bu sınırı uyguluyor. Yalnız gönderilen alan sıkı denetleniyor.
