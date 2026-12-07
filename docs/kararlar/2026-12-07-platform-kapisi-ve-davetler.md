# Platform kapısı, kurum açılışı ve davetler

- **Tarih:** 2026-12-07
- **Durum:** Kabul
- **İlgili:** SEC-040, SEC-041, SEC-045, SEC-050, ARC-030, API-006, Spec 05 §1, issue #17

## Bağlam
Genel kayıt yok (SEC-040). Kurumu platform personeli açıyor, kullanıcılar yalnız davetle katılıyor. E-posta doğrulaması zorunlu ve adres kurumun `allowed_email_domains` listesinden olmalı (SEC-041). Personel API'si ayrı önekte, ayrı rolle ve IP allowlist arkasında (`/platform/api`). Uygulama RLS'ye bağlı `justbot_app` rolüyle çalışıyor; kurum listesi gibi kiracılar arası okumalar bu rolde normalde mümkün değil.

## Karar

**Platform kapısı**
- Sıra: önce IP allowlist (`PLATFORM_ALLOWED_CIDRS`), sonra MFA'sı tamamlanmış panel oturumu, sonra `platform_staff` satırı. Hangisi tutmazsa tutmasın yanıt **404**; dışarıdan bakan kapının var olduğunu öğrenemiyor. Allowlist boşsa kapı tamamen kapalı (varsayılan).
- Yetki DB'den okunuyor: `app_is_platform_staff(role)` fonksiyonu yalnız oturumdaki kullanıcının kendi `platform_staff` satırına bakıyor (invoker yetkisiyle; mevcut "kendi satırını oku" politikası yeterli, SECURITY DEFINER gerekmiyor). `institutions` tablosuna yeni politikalar: her personel okuyabiliyor; ekleme ve güncelleme yalnız `admin`, platform kiracısının kendisi güncellenemiyor. Uygulamadaki kontrol unutulsa da DB reddediyor.
- Personelin konuşma, belge ve mesaj tablolarına politikası yok (SEC-050 değişmedi).
- Kurum oluşturma, etkinleştirme, askıya alma, alan adı değişikliği ve ilk Owner daveti `admin` rolü ve **son 10 dakikada TOTP** (step-up, SEC-045) istiyor. Liste için `support` rolü yetiyor.
- Liste imleçle sayfalanıyor (API-006). İmleç HMAC ile imzalı ve liste adına bağlı.

**Kurum yaşam döngüsü:** oluşturulunca `pending`; personel onayıyla `active`; `suspended` ↔ `active`. Askıdaki ya da onay bekleyen kurum için davet oluşturulamıyor ve kabul edilemiyor. Askıdaki kurumun üyelerinin panel erişimi, kiracı seçimiyle birlikte #18'de kesiliyor.

**Davetler**
- Personel yalnız **ilk Owner'ı** davet edebiliyor: kurumda Owner üyesi varken bu uç 409 dönüyor. Sonraki davetleri Owner panelden gönderiyor (#18, aynı servis).
- Token 32 rastgele bayt. DB'de yalnız SHA-256'sı duruyor, geçerliliği 72 saat, tek kullanımlık; kabul koşullu `UPDATE … WHERE used_at IS NULL` ile yapılıyor, yarışta biri kazanıyor.
- Link `PUBLIC_PANEL_ORIGIN/invite#<token>` biçiminde. Token URL **parçasında** (`#`) olduğu için tarayıcı onu sunucuya, proxy loglarına ve `Referer`'a göndermiyor; panel token'ı gövdeyle POST ediyor.
- Aynı adrese yeni davet, açık ya da süresi dolmuş eski daveti siliyor; eski link ölüyor.
- Geçersiz, süresi dolmuş, kullanılmış, kurumu aktif olmayan ya da alan adı artık izinli olmayan davette yanıt aynı: 404. Kabul ve önizleme IP başına sınırlı.
- **Yeni hesap:** kabul parola belirliyor (#13 politikası), hesabı ve üyeliği tek transaction'da açıyor, ardından MFA'sı tamamlanmamış oturumu başlatıyor. Panel doğrudan TOTP kaydına geçiyor; böylece #16'daki "ilk kayıt penceresi" en aza iniyor.
- **Var olan hesap:** davet ancak o hesapla tam oturum açılmışken ve oturumdaki e-posta davetle aynıysa kabul ediliyor (`/admin/api/invites/join`). Böylece ikinci bir parola doğrulama yolu açılmıyor.

**E-posta doğrulaması:** daveti kabul etmek posta kutusunun kontrolünü kanıtlıyor; token yalnız o adrese, Mailer portundan gönderiliyor. Bu yüzden `email_verified_at` kabul anında doluyor; aynı kanıtı ikinci bir e-postayla istemek güvenliğe bir şey eklemiyor. Doğrulanmamış kullanıcı (ileride e-posta değişikliği gibi durumlar) giriş yapamıyor ve var olan oturumları kimlik doğrulamasından geçemiyor (`_user_active`).

**Alan adı kuralı:** e-postanın alan adı listedeki bir alan adıyla **tam** eşleşmeli; alt alan adları ayrıca listelenmeli. Alan adları küçük harfe çevrilip IDNA ile ASCII'ye dönüştürülüyor; joker yok. Boş liste hiçbir adrese izin vermiyor. Kontrol hem davet oluşturulurken hem kabulde yapılıyor (liste arada değişmiş olabilir).

**Posta gönderimi:** yeni `SmtpMailer` adaptörü (standart kütüphane `smtplib`, `asyncio.to_thread` içinde; yeni bağımlılık yok).
- `SMTP_SECURITY` `tls` / `starttls` / `none`; `none` yalnız local/test'te.
- Dev ortamında Mailpit (yalnız `docker-compose.dev.yml`, arayüzü `127.0.0.1:8025`).
- SMTP ayarlı değilse local/test'te `FakeMailer`; staging/prod'da davet uçları 503 dönüyor.
- Davet önce commit ediliyor, posta sonra gönderiliyor; gönderim başarısız olursa 503 dönüyor ve personel yeniden davet ediyor.

**İlk personel (bootstrap):** `manage.py` bakım rolüyle çalışıyor.
- `platform-domains` platform kiracısının alan adlarını ayarlıyor.
- `invite --institution platform` daveti açıp linki yalnız operatörün terminaline yazıyor; log'a yazılmıyor.
- `grant-staff` / `revoke-staff` personel rolünü veriyor ya da geri alıyor.
- Hepsi denetim kaydına yazılıyor.

**Denetim kaydı:** `institution.created/activated/suspended/domains_changed`, `invite.created/accepted`, `staff.granted/revoked`. Kayıtta e-posta adresi yok; davet, kurum ve kullanıcı yalnız public id'leriyle geçiyor.

## Alternatifler
- *Ayrı doğrulama e-postası:* aynı posta kutusunu ikinci kez kanıtlıyor; sürtünme ekliyor, güvenlik eklemiyor. Reddedildi.
- *Var olan hesap için kabulde parola sormak:* login dışında ikinci bir parola deneme yolu (kilit ve limit ikizi) açıyor. Reddedildi.
- *Kurum listesi için SECURITY DEFINER fonksiyonu:* yetki kontrolü fonksiyonun içinde kalıyor; politika hem okumayı hem yazmayı aynı kurala bağlıyor. Politika seçildi.
- *Allowlist dışına 403:* uç yüzeyini ele veriyor. 404 seçildi.

## Sonuçlar
- Migration 005: `app_is_platform_staff()` ve `institutions` personel politikaları.
- Yeni ayarlar: `PLATFORM_ALLOWED_CIDRS`, `INVITE_IP_LIMIT_PER_MINUTE`, `SMTP_*`, `MAIL_FROM`.
- Askıya almanın panel erişimine etkisi #18'de (kiracı seçimi) tamamlanacak.
