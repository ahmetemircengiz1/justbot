# Destek erişim izinleri

- **Tarih:** 2026-12-07
- **Durum:** Kabul
- **İlgili:** SEC-045, SEC-050, SEC-051, ARC-030, issue #19

## Bağlam
Platform personeli varsayılan olarak kurum verisini göremiyor (SEC-050). Destek için kurum Owner'ı, kapsamı ve süresi (≤ 72 sa) belli bir izin veriyor. Her erişim denetim kaydına yazılmalı ve Owner'a bildirilmeli (SEC-051).

## Karar
- **İzin belirli bir personele veriliyor:** Owner, personelin e-postasını giriyor. Owner `platform_staff` tablosunu okuyamıyor; bu yüzden `support_staff_lookup(email)` adlı dar bir SECURITY DEFINER fonksiyonu kullanılıyor. Fonksiyon yalnız çağıran o kurumun Owner'ıysa ve adres etkin bir personele aitse kimlik döndürüyor, aksi halde NULL. Herkese açık "her personele" izni yok.
- **Verilmesi hassas işlem:** son 10 dakikada TOTP gerekiyor (SEC-045 listesi: "destek erişimi verme"). İptal step-up istemiyor; erişimi daraltmak güvenli yön.
- **Süre ve gerekçe:** süre 1–72 saat; sınır hem API'de hem DB `CHECK` kısıtında. Gerekçe 10–1000 karakter.
- **Kapsam:** `metadata` (kurum ayarları, üyeler, bot ve kaynak üst bilgileri) ya da `content` (konuşmalar, mesajlar, belgeler). `content`, `metadata`'yı da kapsıyor. Bugün okunabilen tek kurum verisi üye listesi; konuşma ve belge uçları M3'te aynı bağımlılıkla (`require_support_access(scope)`) bağlanacak.
- **Her istekte kontrol:** izin, veriyle aynı transaction'da `FOR SHARE` ile okunuyor. Süresi dolmuş ya da iptal edilmiş izin bir sonraki istekte geçersiz; iptal, sürmekte olan bir okumanın bitmesini bekliyor. İzin yoksa yanıt 404.
- **Bildirim:** Owner'lara izin verildiğinde, iptal edildiğinde ve personel eriştiğinde e-posta gidiyor. Erişim bildirimi izin başına ilk erişimde hemen, sonra **saatte en çok bir kez** gönderiliyor (Redis `SET NX`). Her istekte e-posta göndermek Owner'ın gelen kutusunu boğar; ama her erişim ayrıca denetim kaydına yazılıyor.
- **Kapalı başarısız:** erişim bildirimi gönderilmesi gerekirken gönderilemezse (posta ya da Redis hatası) erişim 503 dönüyor ve veri verilmiyor. Bildirilmemiş erişim olmuyor.
- **Bildirim işareti:** Redis'te izin başına `pending` (gönderiliyor, 60 sn) ya da `sent` (1 sa). `pending` iken gelen başka istek 503 alıyor; veri bildirimden önce asla verilmiyor. Gönderim herhangi bir sebeple (posta hatası, beklenmeyen istisna, iptal edilen istek) bitmezse işaret siliniyor.
- **Kurum etkin değilse:** personel erişimi 404 (askıdaki kurumun Owner'ı panele giremediği için izni iptal edemez; izin de çalışmamalı). İptal servis düzeyinde her durumda çalışıyor.
- **Salt okunur oturum:** kapsam uygulama kodunda zorlanıyor; bu yüzden destek oturumu denetim kaydı yazıldıktan sonra `SET TRANSACTION READ ONLY` ile salt okunur. M3'te içerik tabloları gelince, `metadata` izninin içerik tablolarını okuyamaması için DB düzeyinde bir kapsam işareti (politika koşulu) eklenecek.
- **Denetim kaydı:** `support.granted`, `support.revoked`, `support.accessed` (izin, kapsam, kaynak).

## Alternatifler
- *Personel kimliğiyle izin (`usr_…`):* Owner'ın doğrulayamayacağı bir kimlik; e-posta daha anlaşılır. Reddedildi.
- *Her erişimde e-posta:* gürültü, uyarının ciddiyetini düşürüyor. Saatlik özet + eksiksiz denetim kaydı seçildi.
- *Bildirim başarısızsa yine de erişim:* SEC-051 "her erişim bildirilir" diyor. Reddedildi.

## Sonuçlar
- Migration 007: personelin kendi izinlerini okuma politikası, `support_staff_lookup`, definer'ın okuyabilmesi için sahip rolüne iki dar okuma politikası.
- Destek uçları `/platform/api` kapısının arkasında (allowlist, MFA, personel satırı) ve ayrıca geçerli izin istiyor.
