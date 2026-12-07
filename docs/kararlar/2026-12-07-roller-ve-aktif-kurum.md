# Roller, aktif kurum ve son Owner koruması

- **Tarih:** 2026-12-07
- **Durum:** Kabul
- **İlgili:** SEC-002, SEC-045, SEC-049, API-003, API-060, API-061, issue #18

## Bağlam
Bir kullanıcı birden fazla kurumun üyesi olabilir. Panel isteğinin hangi kurum adına yapıldığı ve kullanıcının o kurumdaki rolü, her istekte DB'den belirlenmeli (SEC-002). Rol değiştirme ve üye çıkarma hassas işlemler (SEC-045). Kurumun son Owner'ı, eşzamanlı isteklerde bile düşürülememeli (SEC-049).

## Karar
- **Aktif kurum yolda taşınıyor:** kurum kapsamındaki bütün panel uçları `/admin/api/institutions/{institution_id}/…` altında. Oturuma "seçili kurum" yazılmıyor; böylece iki sekmede iki ayrı kurum birbirini bozmuyor ve her istek hangi kiracıya ait olduğunu kendisi söylüyor. `GET /admin/api/institutions` kullanıcının üyeliklerini listeliyor, panel seçimini buradan yapıyor.
- **`require_role(...)` bağımlılığı:** sırayla MFA'sı tamamlanmış oturuma, sonra yoldaki kuruma üyeliğe, sonra role bakıyor.
  - Üye değilse ya da kimlik yanlışsa 404 (varlık sızmıyor).
  - Kurum askıdaysa 403. Bu, #17'de açık kalan "askıya alınan kurumun panel erişimi" maddesini kapatıyor.
  - Rol yetmiyorsa 403.
  - Hassas işlemlerde son 10 dakikada TOTP de isteniyor (`recent_mfa=True`).
  - Yetki her istekte üyelik satırından okunuyor; rolü düşürülenin yetkisi bir sonraki istekte düşüyor.
- **Üyelerin kendi kurumunu görmesi:** migration 006 `institutions` tablosuna "kiracısız oturumda kendi üye olduğun kurumları oku" politikası ekliyor (`memberships_self_read` ile aynı desen). Yeni SECURITY DEFINER fonksiyonu gerekmedi.
- **Son Owner koruması:**
  - Üyeleri değiştiren her işlem önce kurum satırını `FOR UPDATE` ile kilitliyor. Kilit alındıktan sonra Owner sayısı yeni bir snapshot'la sayılıyor (READ COMMITTED); iki eşzamanlı "düşür" isteğinin ikincisi birincinin sonucunu görüyor.
  - Son Owner'ı düşürmek ya da çıkarmak 409 `last_owner` dönüyor.
  - İşlemi yapanın kendi rolü de aynı transaction'da yeniden okunuyor; arada rolü düşmüşse 403.
- **Rol matrisi (SEC-049):**
  - Üye listesi, davetler, rol ve çıkarma yalnız Owner'a açık.
  - Rol değiştirme, çıkarma ve **Owner rolüyle davet** ayrıca step-up istiyor. Owner daveti fiilen bir rol vermek demek.
  - Matrisin geri kalanı (botlar, kaynaklar, anahtarlar…) ilgili uçlar geldikçe aynı bağımlılıkla bağlanacak; her hücre o uçların testinde.
- **Çıkarma onayı (API-061):** sunucu, gövdede çıkarılan üyenin e-postasını (`confirm_email`) istiyor. Yalnız arayüzde kalan bir onay, betikle atlanabilirdi.
- **Kimlikler:** üye olarak kullanıcının public id'si (`usr_…`), davet olarak `inv_…` kullanılıyor; başka kurumun kimliği 404 dönüyor.
- **Denetim kaydı:** `member.role_changed` (eski ve yeni rol), `member.removed`, `invite.created`, `invite.revoked`.

## Alternatifler
- *Aktif kurumu oturumda tutmak:* çok sekmeli kullanımda yarış ve yanlış kiracıya yazma riski var. Reddedildi.
- *`X-Justbot-Institution` başlığı:* önbellek ve log tarafında görünmez; yol daha açık. Reddedildi.
- *Son Owner kontrolünü yalnız Owner satırlarını kilitleyerek yapmak:* silme, ekleme ve davet kabulü gibi işlemleri tek noktada sıraya koymuyor. Kurum satırı kilidi seçildi.

## Sonuçlar
- Migration 006 (politika).
- Yeni problem kodu `last_owner` (Spec 05 API-003, i18n).
- Davet kabulü de kurum satırını paylaşımlı kilitle tutuyor (#17). Kabul ile üye değişiklikleri bu yüzden zaten sıraya giriyor.
