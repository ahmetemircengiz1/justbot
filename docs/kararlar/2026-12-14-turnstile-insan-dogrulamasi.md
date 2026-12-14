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
    - widget'ın izinli origin'leri dışındaki bir host.
  - İzinli origin yoksa da reddediliyor.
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
