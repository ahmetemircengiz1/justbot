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
- Silme app rolüyle, kurumun kendi kiracı oturumunda, 1.000 satırlık partilerle; bir bot (gate koşuları, izler, önbellek kendi kaskadında) tek başına. Bir tablo ancak bir parti hiç satır silmediğinde biter. Her partide kurumun hâlâ `ended` olduğu yeniden okunur. Belge sürümlerinin dosyaları parti commit'lendikten sonra silinir (başarısız olanı yetim süpürücüsü yakalar).
- `data_deleted_at` yalnız kurumun hiçbir kiracı tablosunda satırı kalmadıysa yazılır (`CHECKED_EMPTY`, test katalogla eşler), `institution.data_deleted` denetim kaydıyla. Satır kalırsa iş hata verir, ertesi gün devam eder.
- Sonra Owner'lara iki dilli onay e-postası; hepsi gidince üyelikler silinir, `owners_notified_at` yazılır, `institution.owners_notified` denetim kaydı. Gönderim başarısızsa ertesi gün yeniden denenir (önceden alan bir Owner ikinci kez alabilir); 7 gün sonra üyelikler yine de silinir ve kayıt başarısız sayıyı tutar.
- Sonlandırılan kurum için arka plan işleri durur: `jobs_due`, `stale_vocabularies`, `stale_bot_profiles`, `knowledge_gap_backlog` onu atlar; kuyruğa girmiş bir iş de çalıştırılmaz (`JobRunner._claim`). Sağlayıcı harcaması olmaz, silme sırasında satırlarına yazan kalmaz.
- Günlük bütçe (25 dk) vadesi gelen kurumlar arasında eşit paylaştırılır: büyük bir kurum diğerlerini 30 gün sınırının ötesine itmez; yarım kalan iş `Partial` döner, zamanlayıcının birikim alarmı uzarsa çalar.
- App rolünün silemediği dört tabloya (`api_keys`, `usage_daily`, `usage_reports`, `support_access_grants`) DELETE grant'i, yalnız `ended` kurum satırlarını gösteren RESTRICTIVE politika ile verildi: aktif bir kurumun satırları bu yetkiyle silinemez (testte doğrulanır).
- Kalanlar: `institutions` satırı ve `audit_log` (yasal saklama; denetim zinciri kurum satırına bağlı). Kullanıcı hesapları global olduğu için silinmez; yalnız üyelikler gider.

## Alternatifler

- Kurum satırını da silmek: denetim zincirinin çapası kaybolur ve `audit_log` append-only; reddedildi.
- Silmeyi sahip rolüyle (RLS'siz) yapmak: kiracı sınırını tek sorguyla aşan güçlü bir yol açar; app rolü + kiracı oturumu + kısıtlayıcı politika daha dar.
- Dışa aktarımı tek ZIP olarak üretmek: büyük kurumda bellek ve süre riski; JSONL akışı + belge başına indirme yeterli.

## Sonuçlar

- Panelde `ended` için ayrı ekran yok (takip işi): Owner dışa aktarım uçlarını panel API'siyle kullanır; panel yalnız 403 görür.
- `downgrade` `ended` kurumları `suspended` yapar (cevap vermemeye devam eder); silinmemiş verileri artık silme işine düşmez. Verisi silinmiş bir kurum o hâlde platform yöneticisince yeniden etkinleştirilebilir (boş ve üyesiz); geri alma yalnız acil durumda, bu bilinerek yapılır.
- Silme yarıda kalırsa (bütçe 25 dk) iş `Partial` döner, ertesi gün kaldığı yerden devam eder; tekrar çalıştırmak güvenli.

## Ek inceleme 1: 7 bulgu (3 orta, 4 düşük), düzeltildi

- Partili silme, eşzamanlı güncellenen satırı atlayıp tabloyu bitmiş sayabiliyordu; ardından `data_deleted_at` kontrolsüz yazılıyordu → tablo, hiç satır silinmeyen partiyle biter; damga yalnız bütün kiracı tabloları boşken yazılır (`CHECKED_EMPTY`, katalog testi).
- İş kuyruğu, sözlük ve profil yeniden kurulumu, bilgi boşluğu geçişi sonlandırılan kurum için sürüyordu → dört due fonksiyonu ve iş alma onu atlar (migration 033).
- İlk kurumda `Partial` dönülünce sonrakiler bekliyordu → bütçe kurumlar arasında paylaştırılır.
- Onay e-postası yeniden denenmiyordu ve damgadan önce gönderiliyordu → damga, e-posta, sonra üyelik silme; başarısız e-posta ertesi gün yeniden (`owners_notified_at`).
- `Partial` dönüşü hata sayısını yutuyordu → hata varsa iş her durumda başarısız.
- Downgrade: verisi silinmiş kurumun yeniden etkinleştirilebilmesi Sonuçlar'a yazıldı; downgrade RLS'li tabloda satırları göremiyordu → `NO FORCE` ile güncelleniyor.
- Test: silme testi izolasyon taramasının her tabloyu dolduran kiracısıyla; dört yeni silme yetkisi gerçek satır siliyor; e-posta hatası, kalan satır ve işçi atlama testleri eklendi.

## Ek inceleme 2: temiz, 3 küçük öneri uygulandı

- Bekleyen onay e-postası işi `Partial` sayar: SMTP uzun süre çalışmazsa zamanlayıcının birikim alarmı çalar.
- Silme testi kurumun dosyalarının silindiğini de doğrular.
- Test yorumu doğru satıra taşındı.
- Uygulanmayan: silme `ctid` ile kalır (`memberships` birleşik anahtarlı; atlanan satırı damga kontrolü yakalar, en kötü bir gün gecikme); `knowledge_gap_backlog` testi ayrıca eklenmedi (aynı filtre, diğer üç fonksiyonla aynı biçimde).

## Ek inceleme 3: property testi, 1 bulgu düzeltildi

- Dışa aktarma akışı için property testi (`backend/tests/test_property_contract_export.py`): her satır tek JSON satırı ve aynen geri okunuyor. Test bir kenar durumu buldu: `ensure_ascii=False` ile U+2028, U+2029 ve U+0085 ham kalıyordu; bunları satır sonu sayan okuyucular (Python `splitlines`, bazı JSONL araçları) bir kaydı ikiye bölerdi → bu karakterler kaçışla yazılıyor; JSON'da yalnız dizgi içinde görünebildikleri için aynı karakter olarak geri okunuyorlar.
