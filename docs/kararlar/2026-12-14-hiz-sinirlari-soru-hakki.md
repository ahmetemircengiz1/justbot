# Katmanlı hız sınırları ve son kullanıcı soru hakkı

- **Tarih:** 2026-12-14
- **Issue:** #84
- **Gereksinimler:** SEC-060, SEC-061, SEC-062, SEC-065, API-003, API-004

## Bağlam

Sohbet ucu (M6), her soruyu katmanlı hız sınırlarından ve son kullanıcı soru hakkından geçirmeli. Mevcut `SlidingWindowLimiter` tek anahtarla çalışıyor. Katmanları sırayla ayrı ayrı çağırmak iki soruna yol açıyor:
- bir üst katmanın reddettiği istek, alt katmanların bütçesini boşuna harcıyor;
- eşzamanlı isteklerde katmanlar arasında yarış oluşuyor.

## Karar

1. **`TieredLimiter.hit(tiers)`:** tek bir Lua betiği bir isteğin bütün katmanlarını birlikte değerlendiriyor.
   - Katmanlar sırayla budanıp sayılıyor. İlk dolu katman isteği reddediyor ve hiçbir katmana kayıt yazılmıyor.
   - Hiçbiri dolu değilse istek bütün katmanlara aynı anda yazılıyor.
   - Başarılı yanıtta RateLimit başlıkları en sıkı katmanın (en az hakkı kalan) değerlerini taşıyor.
   - Reddedilen istek `429 rate_limited` dönüyor; `Retry-After` ve RateLimit başlıkları ekleniyor.
2. **Katman sırası:** genişten dara: global, kurum, bot, widget, `sk_` anahtarı, oturum, IP. Yalnız kimliği bilinen katman denetleniyor. Değerler `Settings`'te (dakikada istek) ve `.env.example`'da.
3. **Soru hakkı:** iki katman.
   - **Özne:** widget'ın rastgele kimliğinin HMAC'i. HMAC widget'a göre ayrılmış (`key_pepper` ile, M6'da bağlanacak); ham kimlik Redis'e ya da loga hiç yazılmıyor.
   - **IP:** özne hakkının 20 katı (SEC-061).

   Hak dolunca `429 usage_limit_reached` dönüyor:
   - `Retry-After` başlığı;
   - `resets_at` (ISO, UTC) ve `resets_local` (kurum saat diliminde `HH:MM`) uzantıları;
   - yerelleştirilmiş bir `detail` metni.

   Kalan hak `Allowance.remaining` olarak `done` olayına konacak (M6).
4. **Rakamlar (OPEN-2 açık):** geçici varsayılan 10 soru / 6 saat. Bir bot kendi rakamlarını verebilir, ama platform üst sınırları (50 soru / 24 saat) aşılamıyor. Geçersiz değerde platform varsayılanı kullanılıyor.
5. **Problem gövdesi:** `ProblemError` artık RFC 9457 uzantı üyeleri taşıyabiliyor. Standart üyeler her zaman önce geliyor. `detail` yalnız servisin koyduğu değerden biçimleniyor; istisna metni hiçbir zaman gövdeye girmiyor.
6. **Redis yok:** her çağrı `LimiterUnavailable` (503) veriyor; limitsiz geçiş yok (SEC-065).

## Alternatifler

- **Her katman için ayrı `SlidingWindowLimiter` çağrısı:** reddedilen istek alt katmanları harcıyor, katmanlar atomik değil. Reddedildi.
- **Sabit pencere sayaçları (INCR + EXPIRE):** daha ucuz, ama pencere sınırında hakkın iki katı kullanılabiliyor. SEC-062 kayan pencere istiyor. Reddedildi.

## Sonuçlar

- **Mesaj metni:** spec'teki "saat HH:MM'de yenilenir" yerine "saat HH:MM itibarıyla yenilenir" kullanılıyor. Türkçede ek ("14:30'da", "18:00'de") okunan sayıya göre değişiyor; "itibarıyla" her saatle doğru.
- **Sohbet ucuna bağlama (M6):**
  - `check_rate` ve `spend_question` çağrıları;
  - öznenin HMAC'i;
  - bot ayarından hakkın okunması;
  - kalan hakkın `done` olayına konması.
- OPEN-2 kararlaştırılınca yalnız yapılandırma değişiyor.

## Ek inceleme 1

İlk tur 6 bulgu verdi, hepsi düzeltildi.

1. **Yenilenme günü.** Pencere birden çok güne yayılabiliyor. Yenilenme bugün değilse (kurum saat diliminde) metin tarihi de taşıyor: "14.12.2026 18:00". Mesaj "Soru hakkınız doldu; {zaman} itibarıyla yenilenir." oldu.
2. **Bilinmeyen saat dilimi.** Saat dilimi bulunamazsa UTC kullanılıyor ve uyarı loglanıyor; 429 hiçbir zaman 500'e dönmüyor.
3. **Adresi bilinmeyen istek.** IP katmanını atlamıyor; böyle isteklerin hepsi tek ortak kovaya sayılıyor (kapalı başarısız).
4. **IP tavanı.** Artık bot başına ve botun bütün widget'ları için tek sayılıyor. Özne hakkı widget başına kalıyor.
5. **Düşürülen sınır.** Kayıt sayısı yeni sınırı aşıyorsa yenilenme zamanı, ayrılması gereken kayda göre (`count - limit`) hesaplanıyor.
6. **Redis anahtarları.** Katman kimlikleri SHA-256 ile özetleniyor; oturum belirteci ya da adres hiçbir anahtar adında açık görünmüyor.

## Ek inceleme 2

İkinci tur tek bulgu verdi, düzeltildi. `ZoneInfo` aşırı uzun ya da tuhaf bir adda `OSError` da veriyor; bu da UTC'ye düşüyor.

## Ek inceleme 3

Üçüncü tur tek bulgu verdi, düzeltildi. IP katmanları adresi `address_key` ile sayıyor:
- IPv4 kanonik biçimiyle;
- IPv6 /64 önekiyle, çünkü bir abone önekin tamamını tutuyor ve arayüz kimliğini değiştirmek yeni bir istemci yaratmıyor;
- IPv4'e eşlenmiş IPv6 kendi IPv4'üyle;
- çözülemeyen adres ortak "unknown" kovasıyla.

## Ek inceleme 4

Dördüncü tur tek bulgu verdi, düzeltildi. Varsayılan IP istek sınırı dakikada 30'du; kampüs NAT'ının arkasındaki öğrencileri reddederdi. Sınır, oturum sınırının 30 katı olan dakikada 300'e çıktı. Bir test, IP sınırının en az 20 oturumluk yer bırakmasını kilitliyor.

## Ek inceleme 5

Beşinci tur 3 bulgu verdi, hepsi düzeltildi.

1. **Global katman.** Varsayılan dakikada 60.000 oldu. Bu, IP sınırının 200 katı ve kurum sınırının 50 katı; birkaç istemci kendi katmanlarını doldurarak bütün kurumları dışarıda bırakamıyor. Tek bir kurumun payını kurum katmanı zaten sınırlıyor.
2. **Kampüs NAT'ında soru tavanı.** IP başına tavan çarpanı `QUESTION_IP_FACTOR` ayarı oldu; varsayılanı SEC-061'deki gibi 20. Öğrencileri tek bir NAT adresinden gelen bir kurumda bu çarpan yükseltilebiliyor. OPEN-2 kararıyla birlikte ele alınacak.
3. **Docker compose.** Yeni ayarların hepsi `docker-compose.yml` dosyasındaki `x-app-env` listesine eklendi. Bir test, compose'un her limit ayarını uygulamaya geçirdiğini kilitliyor.

## Ek inceleme 6

Altıncı tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Bekleme süresi.** Reddedilen istekte artık bütün katmanlar denetleniyor. Ret, en geniş dolu katmanı adlandırıyor, ama bekleme süresi dolu katmanların en geç açılanından hesaplanıyor. Böylece söylendiği kadar bekleyen istemci yeniden reddedilmiyor.
2. **Katmanlar arası pay.** Her ortak katman bir alttakinin en az 10 katı. Varsayılanlar (dakikada):
   - IP: 300;
   - widget: 3.000;
   - bot: 3.000;
   - kurum: 30.000;
   - global: 300.000.

   Tek bir istemci ya da kampüs adresi kendi katmanını doldursa bile ortak katmanlar dolmuyor. Bu ilişkiyi bir test kilitliyor.

## Ek inceleme 7

Yedinci tur tek bulgu verdi, düzeltildi. Vekil sunucunun port eklediği adresler artık çözümleniyor:
- `1.2.3.4:5678` gibi portlu IPv4;
- `[2001:db8::1]` ya da `[2001:db8::1]:443` gibi köşeli parantezli IPv6.

Gerçekten çözülemeyen bir adres hâlâ ortak "unknown" kovasına gidiyor (kapalı başarısız), ama artık `address_unknown` uyarısı da loglanıyor. Böylece yanlış yapılandırılmış bir vekil görünür oluyor. Köşeli parantezsiz IPv6'nın son grubu port sayılmıyor, çünkü adresin parçası.
