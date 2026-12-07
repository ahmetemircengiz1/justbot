# Giriş kilidi: kullanıcı satırı yerine Redis'te, e-postanın HMAC'iyle

- **Tarih:** 2026-12-07
- **Durum:** kabul edildi
- **İlgili:** Spec 04 SEC-043, SEC-062, SEC-065; Spec 01 `users` (failed_login_count, lock_level, locked_until); issue #15

## Bağlam
SEC-043 iki şart koyuyor:
- Hesap başına 5 başarısız girişte artan bir kilit (1, 5, 15, 60 dk).
- Genel hata mesajları.

Issue #15'in kabul kriteri ayrıca "var olan ve olmayan e-posta için yanıt aynı" diyor.

Spec 01, kilit durumu için `users` tablosuna sütunlar koymuştu. Bu sütunlar yalnız **var olan** hesaplar için tutulabilir. Kilit yalnız gerçek hesaplarda devreye girerse, aynı e-postayla 6 kez yanlış parola denemek hesabın var olup olmadığını açığa çıkarır: altıncı deneme gerçek hesapta 429 alır, var olmayan e-postada 401.

## Karar
Kilit durumu Redis'te, e-posta adresi temelinde tutulur. Bu, adresin bir hesaba karşılık gelip gelmediğinden bağımsızdır:

- **Anahtar:** `login:acct:<HMAC-SHA256(K, NFKC+casefold(e-posta))>`. `K` anahtarı `SESSION_SECRET`'ten HKDF ile `justbot/login-throttle/v1` etiketiyle türetilir. Redis'e ham e-posta ya da ham IP yazılmaz.
- **Deneme önce rezerve edilir:** Her giriş denemesi, parola kontrolünden **önce** hesabın sayacına yazılır. Kilit kontrolü de aynı atomik adımda yapılır.
  - Sayaç 24 saatlik pencerede tutulur.
  - 5. rezervasyon kilidi hemen kurar: seviye bir artar (en çok 4) ve hesap `1/5/15/60 dk` kilitlenir. Böylece aynı anda gönderilen onlarca tahminin en çok 5'i Argon2'ye ulaşır; geri kalanlar kilide çarpar.
  - Başarılı giriş sayacı, seviyeyi ve varsa kilidi siler. 5. deneme doğru paroladıysa kullanıcı girer.
  - Kilit yüzünden reddedilen istek parolayı hiç kontrol ettirmediği için sayılacak bir şey yoktur.
  - Seviye, son kilitten 24 saat sonra sıfırlanır.
- **Atomiklik ve saat:** Bütün güncelleme tek bir Lua betiğiyle yapılır. Zaman, uygulama saatinden argüman olarak geçer; testler saati dondurur. Redis TTL'i yalnız temizlik içindir, kararı vermez.
- **Kilitli istek:** Parola doğrulanmadan 429 `rate_limited` ve `Retry-After` döner. Kilit sırasında doğru parola da reddedilir. Var olan ve olmayan adres için davranış birebir aynıdır.
- **İstemci adresi yoksa:** IP olmadan herkes tek bir kovayı paylaşırdı. Bu yüzden istek 503 ile reddedilir ve yapılandırma hatası olarak loglanır.
- **IP sınırı:** IP başına 10/dk, kayan pencereli bir günlükle uygulanır (sıralı küme + Lua). Anahtarda IP'nin HMAC'i kullanılır.
- **Redis erişilemezse:** Giriş 503 `service_degraded` döner (SEC-065); limitsiz giriş yoktur.

Bu karardan sonra `users.failed_login_count`, `lock_level` ve `locked_until` sütunları yazılmaz. Kaldırılmaları ayrı bir migration işidir; şimdilik zararsız duruyorlar.

## Alternatifler
- **DB sütunları (Spec 01'deki ilk tasarım):** Kilit kalıcı ve denetlenebilir olurdu. Ama var olmayan e-postalar için aynı davranışı veremez; hesap varlığını sızdırır.
- **DB sütunları + bilinmeyen adresler için Redis:** İki ayrı kod yolu olur. Zamanlama ve hata davranışında fark çıkması riski de taşır.
- **Kilit yerine yalnız IP sınırı:** Dağıtık parola denemesine (çok IP'den tek hesaba) karşı koruma sağlamaz.

## Sonuçlar
- Redis AOF ile kalıcı (`--appendonly yes`). Redis verisi silinirse kilitler sıfırlanır; IP sınırı ve Argon2 maliyeti yine korumaya devam eder.
- Kilit bir saldırganın bilinen bir e-postayı kilitleyerek gerçek kullanıcıyı dışarıda tutmasına (DoS) izin verir. Bunu sınırlayan iki şey var: en uzun kilit 60 dakika ve seviye 24 saatte sıfırlanıyor. Ayrıca SEC-043 bunu açıkça istiyor. Panelin "kilitlendiniz" mesajı genel kalır.
- **Ters vekil:** IP sınırı istemci adresine bağlıdır. Vekil arkasında uvicorn'un `FORWARDED_ALLOW_IPS` ayarı yalnız vekilin adresine güvenmelidir (asla `*` olmamalı). Aksi halde ya bütün kullanıcılar vekilin tek IP kovasını paylaşır ya da saldırgan `X-Forwarded-For` başlığını taklit eder. Varsayılan `127.0.0.1`'dir; Caddy eklenince deploy'da ayarlanacak.
- **Kabul edilen artık risk (zamanlama):** Argon2 parametreleri sonradan değişirse, eski parametreli hash'i olan bir hesabın yanlış parola yanıtı, var olmayan bir e-postanınkinden (sahte hash güncel parametrelerle) ölçülebilir biçimde farklı sürebilir. Hash'ler ilk başarılı girişte güncel parametrelere taşınır. Parametre değişikliği planlanırsa, eski hash'lerin oranı ve bu fark runbook'ta izlenir.
- `SESSION_SECRET` döndürülürse anahtarlar değişir ve mevcut kilitler düşer; kabul edilebilir.
- Spec 01'in `users` tablosu açıklaması bu kayda işaret eden bir notla güncellendi.
