# Sözleşme sonu: dışa aktarım penceresi ve kalıcı silme (SEC-135, #174)

## Bağlam

SEC-135: kurum sözleşmesi bitince belgeleri, chunk'ları, konuşmaları ve anahtarları 30 gün içinde silinir; silme denetim kaydına yazılır, Owner'a onay e-postası gider; kurum silmeden önce dışa aktarım alabilir. Kurum durumları yalnız `pending/active/suspended` idi; "askıya alma" geri alınabilir ve veriyi tutar, sözleşme sonunu karşılamaz.

## Karar

- Yeni, geri dönüşsüz durum `ended` (migration 033). Platform yöneticisi `POST /platform/api/institutions/{id}/end` ile (taze MFA, CSRF, platform ağı) `active` ya da `suspended` kurumu sonlandırır; `ended_at` yazılır, aynı transaction'da kurumun bütün API anahtarları iptal edilir, denetim kaydı `institution.ended` (`keys_revoked` sayısıyla).
- `ended` kurum hiçbir yerde cevap vermez: anahtar, widget ve panel aramaları `active` ister. Tek istisna Owner'ın dışa aktarımı (`OwnerExport`: Owner + taze MFA, kurum `active` ya da `ended` ve verisi henüz silinmemiş):
  - `POST .../export/conversations`: mesajlar saklandığı gibi, maskeli (SEC-031) JSONL;
  - `POST .../export/documents`: belge listesi (JSONL), her belgenin özgün dosyası `GET .../export/bots/{bot}/documents/{doc}/original` ile;
  - her dışa aktarım `institution.exported` ile denetlenir; satırlar kısa transaction'larda, 500'lük partilerle okunur.
- Pencere 28 gün (`EXPORT_WINDOW`). Günlük iş `contract_end_purge` vadesi gelen kurumları (`ended_institutions_due`, yalnız kiracısız oturumda kimlik döndüren SECURITY DEFINER) siler; günlük iş olduğu için silme en geç 29. günde biter.
- Silme app rolüyle, kurumun kendi kiracı oturumunda, 1.000 satırlık partilerle; bir bot (gate koşuları, izler, önbellek kendi kaskadında) tek başına. Her partide kurumun hâlâ `ended` olduğu yeniden okunur. Belge sürümlerinin dosyaları parti commit'lendikten sonra silinir (başarısız olanı yetim süpürücüsü yakalar). Sonra Owner'lara iki dilli onay e-postası, üyelikler silinir, `data_deleted_at` yazılır, `institution.data_deleted` denetim kaydı (`actor_type=system`).
- App rolünün silemediği dört tabloya (`api_keys`, `usage_daily`, `usage_reports`, `support_access_grants`) DELETE grant'i, yalnız `ended` kurum satırlarını gösteren RESTRICTIVE politika ile verildi: aktif bir kurumun satırları bu yetkiyle silinemez (testte doğrulanır).
- Kalanlar: `institutions` satırı ve `audit_log` (yasal saklama; denetim zinciri kurum satırına bağlı). Kullanıcı hesapları global olduğu için silinmez; yalnız üyelikler gider.

## Alternatifler

- Kurum satırını da silmek: denetim zincirinin çapası kaybolur ve `audit_log` append-only; reddedildi.
- Silmeyi sahip rolüyle (RLS'siz) yapmak: kiracı sınırını tek sorguyla aşan güçlü bir yol açar; app rolü + kiracı oturumu + kısıtlayıcı politika daha dar.
- Dışa aktarımı tek ZIP olarak üretmek: büyük kurumda bellek ve süre riski; JSONL akışı + belge başına indirme yeterli.

## Sonuçlar

- Panelde `ended` için ayrı ekran yok (takip işi): Owner dışa aktarım uçlarını panel API'siyle kullanır; panel yalnız 403 görür.
- `downgrade` `ended` kurumları `suspended` yapar (cevap vermemeye devam eder); silinmemiş verileri artık silme işine düşmez.
- Silme yarıda kalırsa (bütçe 25 dk) iş `Partial` döner, ertesi gün kaldığı yerden devam eder; tekrar çalıştırmak güvenli.
