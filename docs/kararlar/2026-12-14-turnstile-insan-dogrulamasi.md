# Turnstile insan doğrulaması (SEC-064)

## Bağlam

SEC-064'e göre widget oturumu açılırken Cloudflare Turnstile doğrulaması yapılmalı (görünmez mod, `HumanCheck` portu). Platform yöneticisi şüpheli trafikte bir widget'ı "her zaman sor" moduna geçirebilmeli. Issue #86'nın kabul ölçütleri:
- secret loglanmıyor;
- giden istek ortak istemciden geçiyor;
- erişilemeyen doğrulayıcı kapalı başarısız;
- token tek kullanımlık.

Widget oturum ucu ve `widgets` tablosu M6'da geliyor.

## Karar

- **Adaptör (`providers/turnstile.py`).**
  - `siteverify`'a tek bir POST, ortak dış istemciden (allowlist'e `challenges.cloudflare.com` eklendi; yönlendirme yok, yanıt 16 KB ile sınırlı).
  - Turnstile secret'ı başlıkta kabul etmiyor, yalnız gövdede; gövde yalnız o hosta gidiyor. Secret repr'de, logda ve hata ayrıntısında görünmüyor.
  - Kötü, süresi dolmuş ya da tekrar kullanılmış token bir cevap (`ok=False`).
  - Yanlış secret `AUTH`, iç hata ya da bilinmeyen kod `UNAVAILABLE` (ProviderError).
  - Başka bir eylem için çözülmüş token reddediliyor.
  - Çözüldüğü host sonuca ekleniyor.
- **Kapı (`services/limits/human.py`, `HumanGate.require`).**
  - Token, doğrulayıcıya sorulmadan önce Redis'te (`SET NX`, 330 sn) talep ediliyor. Tekrar kullanım, eşzamanlı olsa bile, doğrulayıcıya hiç gitmeden reddediliyor.
  - Şüpheli her durum `403 human_check_failed`:
    - kötü token;
    - erişilemeyen doğrulayıcı;
    - başka eylem;
    - platformun sohbet origin'i dışındaki bir host (bkz. Ek inceleme 4).
  - Sohbet origin'i verilmemişse de reddediliyor.
  - Redis yoksa `503` (SEC-065).
- **Mod.** `human_check_mode(widget ayarları)` yalnız açıkça `"always"` ise "her zaman sor", aksi halde görünmez. İstemci zorluğu buna göre gösteriyor; sunucu her iki modda da aynı denetimi yapıyor. Ayarı değiştiren yönetici ucu ve sütun, `widgets` tablosuyla M6'da geliyor.
- **Kurulum.**
  - `TURNSTILE_SECRET_KEY` varsa Turnstile kullanılıyor.
  - Yoksa yerel ve test ortamında sahte port kullanılıyor.
  - Gerçek modda secret yoksa doğrulayıcı yok; widget oturumu açılamıyor (kapalı başarısız).

## Alternatifler

- **Yalnız Turnstile'ın kendi tekrar kontrolüne güvenmek (`timeout-or-duplicate`):** her tekrar Cloudflare'e bir çağrı demek; ağ hatasında da belirsiz kalıyor. Yerel talep hem ucuz hem kesin.
- **Talebi doğrulamadan sonra yazmak:** eşzamanlı iki istek ikisi de geçebiliyor. Önce talep, sonra doğrulama.

## Sonuçlar

- Doğrulayıcı geçici olarak erişilemezse o token yanıyor; widget yeni bir token alıp yeniden deniyor (Turnstile görünmez modda bunu kendisi yapıyor).
- Host denetimi Turnstile'ın bildirdiği hosta dayanıyor. Tarayıcı dışı bir istemci bu hostu sahteleyemiyor, çünkü token Cloudflare'de o hostta çözülüyor.

## Ek inceleme 1

İlk tur 5 bulgu verdi, hepsi düzeltildi.

1. **500 yok.** `send()` içinde aşırı büyük bildirilen yanıt ya da başlatılmamış dış istemci artık ProviderError. Kapı da doğrulayıcıdan gelen her istisnayı reddetmeye çeviriyor.
2. **Host tek biçimde karşılaştırılıyor.** Hem origin'ler hem bildirilen host `httpx.URL` ile ayrıştırılıyor: şema, kullanıcı bilgisi, port, yol ve IPv6 köşeli parantezleri atılıyor; küçük harfe çevriliyor; sondaki nokta siliniyor. Çıplak IPv6 da tanınıyor. Joker origin (`*.ytu.edu.tr`) hiçbir hostla eşleşmiyor, çözülemeyen origin de boş hostla. Widget'ların origin listesi M6'da tam host olarak tutulacak.
3. **Karar veremeyen doğrulayıcı token'ı yakmıyor.** Doğrulayıcı erişilemez, kafası karışık ya da hatalıysa talep geri alınıyor ve aynı token yeniden denenebiliyor. Doğrulayıcının "hayır" dediği token ise kullanılmış sayılıyor.
4. **Eski .env dosyaları.** Turnstile secret'ı ayarlıysa `challenges.cloudflare.com` dış istek allowlist'ine kendiliğinden ekleniyor.
5. **Secret yalnız API'de.** `TURNSTILE_*` değişkenleri ortak ortam bloğundan çıkarıldı; yalnız `api` servisine veriliyor, worker almıyor.

`.lower()` mutantı hayatta kaldı, çünkü `httpx.URL.host` zaten küçük harf döndürüyor (eşdeğer mutant). Satır savunma amaçlı tutuluyor.

## Ek inceleme 2

İkinci tur 2 bulgu verdi, ikisi de düzeltildi.

1. **`bad-request` bizim hatamız.** Cloudflare'in `bad-request` kodu artık ziyaretçinin token'ına yüklenmiyor. Yanlış secret gibi `AUTH` sağlayıcı hatası sayılıyor: hata seviyesinde loglanıyor ve token geri alınıyor.
2. **Varsayılan allowlist dar.** Varsayılan yalnız Gemini. `challenges.cloudflare.com` yalnız Turnstile secret'ı ayarlıysa ekleniyor; secret'ı olmayan worker'dan bu hosta çıkış yok.

## Ek inceleme 3

Üçüncü tur 2 bulgu verdi, ikisi de düzeltildi.

1. **İptal edilen doğrulama token'ı yakmıyor.** İstemci ayrılır ya da istek zaman aşımıyla iptal edilirse talep yine geri alınıyor. Geri alma `asyncio.shield` altında tamamlanıyor ve iptal yukarı iletiliyor.
2. **Üretimde gerçek secret.** Yerel ve test dışındaki ortamlarda Turnstile secret'ı şunlardan biriyse doğrulayıcı kurulmuyor:
   - eksik;
   - yer tutucu;
   - Cloudflare'in test secret'larından biri (`1x…`, `2x…`, `3x…`).

   Bu durumda hata loglanıyor ve `/health/deep` `human_check: fail` gösteriyor. API yine açılıyor; yalnız widget oturumları açılmıyor. Bu, sağlayıcılar için seçilen davranışla aynı. Secret'ı almayan worker etkilenmiyor, çünkü denetim `Settings` doğrulamasında değil, API'nin kurulumunda yapılıyor.

## Ek inceleme 4

Dördüncü tur tek bulgu verdi, düzeltildi. Sohbet arayüzü her zaman barındırılan sayfada (iframe) çalışıyor (SEC-092, API-031); Turnstile de orada çözülüyor. Bu yüzden bildirilen host, widget'ı gömen üniversite sitesi değil, platformun sohbet origin'i oluyor.

Kapı artık hostu `chat_origins` (yani `PUBLIC_CHAT_ORIGIN`) ile karşılaştırıyor. Widget'ın hangi sitede gömülü olduğu SEC-092'nin üç katmanında denetleniyor: ata origin, `frame-ancestors` ve doğrudan erişim ayarı. Önceki eklerde geçen "widget'ın izinli origin'leri" ifadesi bu anlamda düzeltilmiştir.

## Ek inceleme 5

Beşinci tur 2 bulgu verdi.

1. **Secret bir kez kırpılıyor (düzeltildi).** `TURNSTILE_SECRET_KEY` ayarlar yüklenirken kırpılıyor. Böylece üretim denetimi, allowlist eklemesi ve adaptör aynı değeri görüyor. Yalnız boşluktan oluşan değer secret yok sayılıyor.
2. **Cloudflare test anahtarlarıyla yerel deneme (kabul edilen sınır).** Cloudflare'in sahte doğrulama cevabı başka bir host ve eylem bildiriyor; kapı bunları reddediyor. Güvenlik denetimleri test anahtarı için gevşetilmiyor. Yerel geliştirme ve testlerde sahte doğrulayıcı (`FakeHumanCheck`) kullanılıyor; gerçek Turnstile yalnız gerçek site anahtarıyla, sohbet origin'inde deneniyor. Üretimde test anahtarları zaten reddediliyor (Ek inceleme 3).
