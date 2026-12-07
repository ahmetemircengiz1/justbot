# Panel erişim token'ı: JWT yerine sürümlü, HMAC imzalı opak token

- **Tarih:** 2026-12-07
- **Durum:** kabul edildi
- **İlgili:** Spec 04 §7.3 (SEC-046, SEC-047, SEC-048), SEC-001, SEC-002, Spec 01 `user_sessions`, issue #14

## Bağlam
Panel oturumu iki token'la yürür. Erişim token'ı 15 dakika yaşar. Refresh token rastgele üretilir, hash'li saklanır ve her kullanımda döner. Issue #14 erişim token'ının biçimini seçmemizi istiyor. Bu seçimde iki risk sınıfı kapatılmalı:
- **alg-none:** imzasız token'ın kabul edilmesi.
- **Anahtar/algoritma karışıklığı:** token'ın kendi başlığıyla doğrulama algoritmasını seçtirmesi (ör. RS256 → HS256).

SEC-002'ye göre yetki kararı her istekte veritabanından verilir. Token'daki iddialar yetki kaynağı değildir.

## Karar
Erişim token'ı kendi tanımladığımız sabit biçimde, HMAC-SHA256 ile imzalı opak bir dizgedir:

```
v1.<base64url(yük)>.<base64url(etiket)>
yük    = user_id (16 bayt) ‖ family_id (16 bayt) ‖ issued_at (8 bayt, Unix sn) ‖ expires_at (8 bayt)
etiket = HMAC-SHA256(K_access, "v1." ‖ base64url(yük))
K_access = HKDF-SHA256(SESSION_SECRET, info="justbot/panel-access-token/v1")
```

**Doğrulama sırası:**
1. Toplam uzunluk ve tam biçim kontrol edilir. Sürüm `v1` dışında bir şeyse token reddedilir.
2. base64url katı biçimde çözülür: dolgu yoktur, kanonik olmayan kodlama reddedilir.
3. Etiket sabit zamanlı karşılaştırılır.
4. `expires_at` kontrol edilir.
5. Veritabanında ailenin güncel (dönmemiş, iptal edilmemiş) satırı aranır. Satırın mutlak ömrü dolmamış ve hareketsizlik sınırı aşılmamış olmalı.
6. Kullanıcının durumu `active` olmalı.

Bu adımlardan biri tutmazsa yanıt 401'dir.

Algoritma ve anahtar token'dan okunmaz; sürüm önekine bağlıdır. Bu yüzden alg-none ve anahtar karışıklığı sınıfı yapısal olarak yoktur.

**Anahtar ayrımı:** Aynı `SESSION_SECRET`'ten HKDF ile amaç etiketli alt anahtarlar türetilir: erişim token'ı ve IP hash'i (`justbot/ip-hash/v1`). Bir amacın anahtarı başka bir amaçta kullanılamaz.

**Refresh token:**
- 32 bayt `secrets.token_bytes` değeridir; base64url olarak taşınır.
- Veritabanında SHA-256 özeti tutulur. 256 bitlik rastgele değer kaba kuvvetle bulunamaz; bu yüzden yavaş hash gerekmez.
- Her kullanımda yeni satır açılır ve eski satır `rotated_at` ile kapanır. Bu işlem tek koşullu `UPDATE ... WHERE rotated_at IS NULL AND revoked_at IS NULL` ile atomiktir.
- Dönmüş bir token yeniden gelirse aile `reuse_detected` nedeniyle iptal edilir. Eşzamanlı iki refresh'te ikincisi de bu yola düşer.
- Tanınan bir **ödünç süre (grace) yoktur**. Panel istemcisi refresh'i Web Locks API ile sekmeler arasında tek seferde yapar.

**Çerezler:**
- Her iki çerez `__Host-` önekli ve `HttpOnly; Secure; SameSite=Strict; Path=/` niteliklidir:
  - `__Host-jb_access`: `Max-Age` 900 sn.
  - `__Host-jb_refresh`: `Max-Age` ailenin kalan mutlak ömrü.
- Spec "Path kısıtlı" der. `__Host-` öneki tarayıcıda `Path=/` ve `Domain` yokluğunu zorunlu kılar. Biz `__Host-`'u seçtik, çünkü alt alan adından çerez enjeksiyonunu ve gölgelemeyi kapatır; bu, yol kısıtından daha güçlü bir garanti verir. Panel ve API aynı origin'de olduğu için yol kısıtı ek bir sınır sağlamazdı.

**CSRF:** `/admin/api` altında durum değiştiren her istek (GET/HEAD/OPTIONS dışında) iki koşulu sağlamalıdır:
- `X-Justbot-CSRF: 1` başlığı taşır.
- `Origin` başlığı `PUBLIC_PANEL_ORIGIN` ile birebir aynıdır.

Eksik ya da uyumsuzsa yanıt 403'tür. `SameSite=Strict` bunun yanında ikinci katmandır.

**MFA kapısı:** `AdminSession` bağımlılığı, oturumda MFA doğrulaması (`mfa_verified_at`) yoksa 403 döner. Kimlik doğrulanmış ama adım eksik; 401 ise "yeniden giriş yap" anlamına gelirdi. MFA'sı henüz tamamlanmamış oturumun yapabileceği işler (#16'da TOTP kaydı ve doğrulaması) `PendingMfaSession` ile ayrıca işaretlenir. Çıkış ucu iki çerezden birini kabul eder: erişim token'ının süresi dolmuşsa refresh çerezinin kanıtladığı aile iptal edilir. Çerezler her durumda silinir. Böylece MFA kontrolünü unutmak, varsayılan olarak reddedilmek anlamına gelir.

## Alternatifler
- **JWT (HS256, `alg` sabitlenmiş kütüphane çağrısıyla):** yaygın bir biçim, ama başlıktaki `alg`/`kid` alanları tarihsel hata sınıflarının kaynağı. Bize sağladığı tek kazanç (öz-tanımlılık) SEC-002 yüzünden kullanılamıyor, çünkü her istekte DB okuyoruz. Ek bağımlılık getirir.
- **PASETO v4.local / v4.public:** sürüm-bağlı tasarım bizimkiyle aynı fikir. Ama ek bağımlılık getirir ve şifreleme gerekmez: yükte gizli bir şey yok.
- **Yalnız opak oturum kimliği (erişim token'ı olmadan, her istekte refresh benzeri arama):** en basit seçenek. Ama spec'teki 15 dk/14 gün ayrımını ve refresh rotasyonuyla çalınma tespitini kaybettirir.
- **Refresh'te ödünç süre (ör. 30 sn içinde eski token kabul):** çoklu sekme yarışlarını yumuşatır, ama çalınan token'a da aynı pencereyi açar. Güvenlik önceliği gereği reddedildi.

## Sonuçlar
- **Oturumun anında iptali:** erişim token'ı her istekte aile satırına bağlı olduğundan çıkış, "tüm oturumlardan çık" ve çalınma tespiti, 15 dakikalık erişim token'ı bitmeden de hemen etkili olur.
- **`SESSION_SECRET` döndürme:** yalnız erişim token'larını geçersiz kılar. Refresh token'ları anahtardan bağımsız olduğu için kullanıcı oturumdan atılmaz. Ancak IP hash'leri yeni anahtarla farklı çıkar; bu değerler yalnız adli inceleme ve görüntüleme için tutulur.
- **Ham IP saklanmaz.** `ip_hash` anahtarlı HMAC'tir; anahtar olmadan IP'ye geri çevrilemez.
- **Saat:** oturum zamanları uygulama saatinden gelir (`app.state.clock`). Testler saati dondurarak süre dolumu ve hareketsizlik senaryolarını gerçek token'larla sınar.
- **Refresh ucu hız sınırı:** #15'teki Redis sınırlayıcısı gelince eklenir.
- **Oturum olayları:** audit_log'a yazımı #20'de bağlanır. O zamana kadar `reuse_detected` uyarı düzeyinde loglanır; log'a token ya da IP yazılmaz.
