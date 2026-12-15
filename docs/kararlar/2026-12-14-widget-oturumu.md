# Widget oturumu: `pk_` + origin + Turnstile → kısa ömürlü token

- **Tarih:** 2026-12-14
- **Durum:** Kabul edildi
- **Issue:** #94
- **Gereksinimler:** Spec 05 §3 (`POST /v1/widget/sessions`), SEC-092, SEC-061, SEC-064, SEC-065, API-003

## Bağlam

Sohbet arayüzü her zaman barındırılan sayfada (iframe) çalışıyor. Sayfa sohbet uçlarını çağırmadan önce kısa ömürlü bir oturum token'ı almalı. SEC-092, "hangi sitede gömülü" sorusunu üç katmanda cevaplıyor:

1. `frame-ancestors` (#97);
2. sunucu kontrolü: gömen origin tam eşleşmeli;
3. doğrudan erişim ayarı.

Tarayıcı dışı istemciler bu bilgileri sahteleyebildiği için asıl koruma limitler, bütçeler ve Turnstile.

## Karar

1. **Açılış (`POST /v1/widget/sessions`).** Denetimler ucuzdan pahalıya sıralanıyor; böylece sel düşük maliyetle reddediliyor:
   1. `Origin` başlığı platformun sohbet origin'i;
   2. IP başına dakikada 300 açılış (`WIDGET_SESSION_IP_LIMIT_PER_MINUTE`);
   3. `pk_` etkin bir widget'ı ve etkin bir kurumu gösteriyor;
   4. gömen origin widget'ın `allowed_origins` listesinde tam eşleşiyor (kanonik biçim); origin yoksa widget'ta "doğrudan erişim" açık;
   5. sohbet sayfasında `widget_session` eylemiyle çözülmüş, tek kullanımlık bir Turnstile token'ı.

   Hatalar genel: `unauthorized` (anahtar), `origin_not_allowed`, `human_check_failed`. Neden yalnız logda. İnsan doğrulaması kurulmamışsa 503.
2. **Token:** `ws1.<b64url(payload)>.<b64url(etiket)>`.
   - Payload: widget, kurum, özne HMAC'i, gömen origin'in SHA-256'sı (doğrudan erişimde sıfır), zincir başlangıcı, veriliş ve bitiş zamanları.
   - İmza: `WIDGET_TOKEN_SECRET`'tan türetilen anahtarla HMAC-SHA256.
   - Ömür 15 dk; panel erişim token'ıyla aynı tasarım.
3. **Sessiz yenileme (`POST /v1/widget/sessions/refresh`, `Authorization: Bearer`):**
   - Geçerli token aynı bağlarla yenileniyor; Turnstile tekrar sorulmuyor.
   - Zincir, insan doğrulamasından en çok 12 saat sonra bitiyor; sonra sayfa yeniden Turnstile'dan geçiyor.
   - Her kullanımda widget yeniden okunuyor: widget kapanınca ya da kurum askıya alınınca oturumlar hemen bitiyor.
   - Anahtar döndürme hem yeni açılışı kapatıyor hem de çalışan oturumları bir sonraki kullanımda bitiriyor (Ek inceleme 5).
4. **Özne (SEC-061):** sayfanın bölümlenmiş depolamasındaki rastgele kimlik (22–64 karakter base64url) sunucuda widget'a bağlı HMAC'e çevriliyor. Ham kimlik token'da, Redis'te ve logda yok.
5. **Kalan hak:** oturum cevabı öznenin widget'taki kalan sorusunu ve yenilenme zamanını sayaç artırmadan bildiriyor. Bunun için limiter'a salt okunur bir `peek` eklendi.
6. **Config:** insan doğrulamasının modunu ve Turnstile site anahtarını (herkese açık değer) döndürüyor.
7. **"Her zaman sor" (SEC-064):** yalnız platform yöneticisi değiştiriyor (`PUT /platform/api/institutions/{id}/widgets/{wid}/human-check`); işlem denetim kaydına giriyor. Panel bu alanı değiştiremiyor. Sunucu iki modda da token istiyor; mod yalnız sayfanın Turnstile'ı nasıl göstereceğini belirliyor.

## Alternatifler

- **Uzun ömürlü token, yenilemesiz:** reddedildi. Sızan token uzun süre işe yarardı.
- **Yenilemede de Turnstile:** reddedildi. 15 dakikada bir kullanıcıya bulmaca göstermek SEC-064'ün "görünmez mod" amacına aykırı. 12 saatlik zincir sınırı dengeyi sağlıyor.
- **Anahtar döndürünce oturumları da bitirmek:** ertelendi. Döndürme kötüye kullanılan anahtarı durdurmak için. Zaten açık oturumlar 12 saati geçemiyor ve widget kapatılarak hemen bitirilebiliyor.

## Sonuçlar

- #95 sohbet ucu `authenticate` ile token'ı doğrulayacak; `spend_question` özne olarak `subject_hex`'i, widget olarak `public_id`'yi kullanacak.
- #97'deki sayfa:
  - rastgele özne kimliğini bölümlenmiş depolamada tutacak;
  - Turnstile'ı `widget_session` eylemiyle çalıştıracak;
  - token'ı süresi dolmadan yenileyecek.

## Ek inceleme 1

İlk tur 4 bulgu verdi, hepsi düzeltildi.

1. **Tek anahtar hesaplayıcı.** `KEY_PEPPER` boşken yerel ve test ortamında her `from_settings` çağrısı başka bir rastgele biber üretiyordu. Panelin hash'lediği anahtar oturum kapısında bulunamıyordu. Artık tek örnek iki servise de veriliyor.
2. **"Her zaman sor" sunucuda zorlanıyor.** Mod yalnız sayfaya bildiriliyordu; config'i yok sayan bir istemci görünmez widget'ı çözüp geçebilirdi.
   - Bu mod için ayrı, etkileşimli bir Turnstile widget'ı var: `TURNSTILE_ALWAYS_SITE_KEY` ve `TURNSTILE_ALWAYS_SECRET_KEY`.
   - Sunucu, bu moddaki widget'ın token'ını yalnız o widget'ın secret'ıyla doğruluyor. Görünmez widget'ın token'ı orada geçmiyor.
   - Anahtar tanımlı değilse bu moddaki widget'lar oturum açmıyor (503, kapalı başarısızlık).
   - Config, widget'ın moduna uygun site anahtarını döndürüyor.
3. **CORS (SEC-102).** Sohbet sayfası ayrı origin'de ve JSON gövde ile `Authorization` başlığı gönderiyor; tarayıcı ön uçuş isteği yapıyor.
   - Yalnız `/v1/` uçlarında ve yalnız sohbet origin'ine izin veriliyor; kimlik bilgisi yok.
   - Panel ve platform uçları CORS başlığı almıyor.
4. **Yenileme de sınırlı.** Yenileme ucu, açılışla aynı IP sınırına tabi; ayrı bir sayaç tutuluyor.

## Ek inceleme 2

İkinci tur 4 bulgu verdi, hepsi düzeltildi.

1. **Staging'de http sohbet origin'i.** Ayarlar yalnız prod'da https istiyor. API, staging'de http sohbet origin'iyle açılışta çöküyordu; artık prod dışındaki her ortamda http kabul ediliyor.
2. **Kaldırılan origin ya da kapatılan doğrudan erişim oturumu bitiriyor.** Token'ın her kullanımında bağlar yeniden denetleniyor: gömen origin hâlâ `allowed_origins`'te mi, ya da doğrudan erişim hâlâ açık mı. Değilse 401.
3. **"Her zaman sor"a geçiş açık oturumları bitiriyor.** Token, zinciri açan insan doğrulamasının modunu taşıyor. Widget "her zaman sor"a geçince görünmez modla açılmış zincirler bir sonraki kullanımda 401 alıyor. Etkileşimli doğrulamayla açılanlar sürüyor.
4. **İki Turnstile widget'ı farklı olmalı.** İki secret ya da iki site anahtarı aynıysa ayarlar reddediliyor. Aksi halde görünmez token "her zaman sor"da geçerdi.

Eşdeğer mutant: yenilemede zincir sınırı denetimini kaldırmak. Token'ın ömrü zaten zincir sonunda bitiyor (`min(now + 15 dk, başlangıç + 12 sa)`); denetim savunma katmanı olarak kaldı.

## Ek inceleme 3

Üçüncü turda tek bulgu çıktı ve düzeltildi. İkinci turdaki düzeltme yalnız `localhost` ve `127.0.0.1` için http'ye izin veriyordu; staging'de başka bir host üzerinden http ile sunulan sohbet origin'i (ör. `http://chat.staging.internal:8081`) API'yi açılışta yine çökertiyordu. Artık prod dışında platformun kendi sohbet origin'i her hostta http olabiliyor. Gömen site origin'leri için kural değişmedi: http yalnız localhost'ta kabul ediliyor.

## Ek inceleme 4

Dördüncü turda tek bulgu çıktı ve düzeltildi. `location.ancestorOrigins` olmayan tarayıcılarda (Firefox) sohbet sayfası gömen siteyi `document.referrer`'dan okur. Bu değer hiçbir zaman çıplak origin değildir: en az `https://uni.edu/`, gevşek politikalarda tam URL, doğrudan açılışta da boş dizgedir. Bu yüzden oturum açılamıyordu.

Düzeltme:
- Sunucu gelen değeri origin'e indiriyor: şema, host ve port kalıyor.
- Kimlik bilgisi taşıyan ya da ayrıştırılamayan değer olduğu gibi `canonical_origin`'e gidiyor ve reddediliyor.
- Boş dizge doğrudan erişim sayılıyor, yani yalnız `direct_access` açıksa geçiyor.

Başka sitenin yolunda geçen bir host adı ya da benzer görünen bir alan adı yine reddediliyor.

## Ek inceleme 5

Beşinci tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Kalan hakkın yenilenme zamanı.**
   - Salt okunur `peek`, limit düşürüldüğünde `hit` ile aynı girdiyi (sayı − limit) baz alıyor; bildirilen zaman, bir sonraki sorunun gerçekten kabul edileceği zamanla aynı.
   - Hiç soru sayılmamış öznede `resets_at` artık `null`; eskiden "24 saat sonra" gibi yanıltıcı bir zaman dönüyordu.
2. **Anahtar döndürme çalışan oturumları bitiriyor.**
   - Token, onu açan `pk_` anahtarının HMAC özetinin ilk 8 baytını taşıyor.
   - Her kullanımda bu işaret widget'ın güncel `key_hash`'iyle karşılaştırılıyor. Anahtar döndürülünce eski anahtarla açılmış oturumlar bir sonraki yenilemede ya da soruda 401 alıyor.
   - Önceki kararın yerine geçti: kötüye kullanılan anahtar döndürüldüğünde 12 saat beklemek kabul edilmedi.

## Ek inceleme 6

Altıncı tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Redis anahtarında IP yok.** Oturum açma ve yenileme sınırlayıcıları istemci adresini düz metin olarak anahtar adına koyuyordu. Artık adres, widget oturum secret'ından türetilen anahtarla HMAC'leniyor. Anahtarsız bir hash, IPv4 uzayı taranarak geri çevrilebilirdi.
2. **Sohbet origin'i ayarlarda doğrulanıyor.** Kapının karşılaştırdığı kanonik biçimin reddettiği değerler artık ayarlar yüklenirken `PUBLIC_CHAT_ORIGIN` adıyla hata veriyor; eskiden uygulama fabrikasında isimsiz bir 400 ile çöküyordu. Reddedilen değerlere örnek: yol içeren bir adres, alt çizgi içeren bir Docker servis adı.
