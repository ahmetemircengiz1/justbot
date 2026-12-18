# Kurum ayarları: öğrenci numarası deseni ve konuşma saklama süresi

- Tarih: 2026-12-18
- Issue: #113 (ikinci PR)
- Gereksinimler: SEC-030, SEC-045, SEC-049, SEC-132, API-060, Spec 05 §6.1 "Kurum ayarları"

## Bağlam

- `institutions.student_number_format` 016'dan beri var. Girdi maskeleme, saklama öncesi maskeleme ve çıktı muhafızı bu alanı okuyor (`BotProfile.student_number_format` → `AnswerVerifier`). Ancak kurumun bu alanı ayarlayacağı bir yer yoktu.
- SEC-132'ye göre maskeli konuşmalar 90 gün sonra silinir ve kurum bu süreyi kısaltabilir. Kodda süre sabitti: `CONVERSATION_LIFETIME`.
- Aydınlatma metni bağlantısı widget başına zaten var (#110). Destek erişimi uçları da hazır (#53).

## Karar

1. **Migration 021:** `institutions.conversation_retention_days smallint NOT NULL DEFAULT 90 CHECK (1..90)`.
   - Yeni konuşmanın `expires_at` değeri `now + gün` olur (`settings.retention`, üstten 90'la sınırlı).
2. **Süre kısalınca** mevcut konuşmalar da öne çekilir: `expires_at = started_at + gün`.
   - Uygulama rolünün `conversations.expires_at` üzerinde UPDATE yetkisi yok. Bu yetkiyi açmak yerine `SECURITY DEFINER` bir fonksiyon eklendi: `cap_conversation_retention(gün)`.
   - Fonksiyon yalnız `app.institution_id` ile seçili kurumun satırlarına dokunur, yalnız 1..90 günü kabul eder ve yalnız **düşürür**.
   - Kiracı ayarlı değilse hiçbir satır değişmez. Süre uzatılınca hiçbir konuşmanın süresi uzamaz.
   - Saklama süresi geçmiş satırları silme işi (purge) ayrı bir iş; liste, gösterge ve sohbet süresi geçmiş konuşmayı zaten göstermiyor.
3. **Uç:** `GET/PATCH /admin/api/institutions/{id}/settings`.
   - Okuma Owner'a açık. Değişiklik Owner + son 10 dakikada TOTP ister (SEC-045).
   - Değişiklik sırasında kurum satırı kilitlenir ve çağıranın hâlâ Owner olduğu yeniden kontrol edilir.
   - Yalnız gönderilen alan değişir. Desen `null` ya da boş gönderilirse silinir.
   - Desen `pii.compile_student_format` ile denetlenir; hatalıysa 422 `invalid_student_number_format` döner. Saklama süresi katı tamsayıdır; aralık dışındaysa 422 `invalid_retention_days` döner.
4. **Denetim kaydı** (`institution.settings_changed`):
   - Desenin kendisi yazılmaz; yalnız "değişti" ve "tanımlı" bilgisi.
   - Saklama süresinin eski ve yeni değeri ile öne çekilen konuşma sayısı yazılır.
   - Değişiklik yoksa kayıt yazılmaz.
5. **Desen bir sonraki sorudan itibaren geçerli olur;** önbellek yok. Uçtan uca test: panelden desen ayarlanır; aynı soru test konsolunda önce maskesiz, sonra maskeli gelir ve çıktı muhafızı deseni alır.

## Alternatifler

- `GRANT UPDATE (expires_at)`: uygulama rolü konuşmanın süresini uzatabilirdi. Reddedildi.
- Süreyi yalnız yeni konuşmalara uygulamak: kurum süreyi kısalttığında eski konuşmalar 90 gün kalırdı; SEC-132'nin amacına aykırı.

## Sonuçlar

- Saldırı içeriklerinin kurum onayıyla dışa aktarımı (SEC-013) bu PR'da yok. Engellenen sorular bugün yalnız loglanıyor, saklanmıyor; bu iş için maskeli yeni bir tablo ve onay anahtarı gerekiyor. Kullanıcıya soruldu (ertelendi).

## Panel ekranı

- **Adres:** `/admin/i/{id}/settings`. Menü bağlantısını yalnız Owner görür. Owner olmayan biri adresi açarsa ekran durumu söyler ve sunucuya istek atmaz.
- **Maskeleme ve saklama formu:**
  - Desen sunucunun kuralıyla aynı biçimde denetlenir; geçerliyse örnek bir numara gösterilir.
  - Sunucuya yalnız değişen alan gönderilir. Desen boş bırakılırsa `null` gider ve desen kaldırılır.
  - Saklama süresi kısaltılırken "geri alınamaz" uyarısı çıkar. Kayıttan sonra kaç konuşmanın öne çekildiği söylenir.
  - Kaydetmek için doğrulama kodu yeniden istenir.
- **Aydınlatma metni:** bağlantı widget başına tanımlanır. Bu ekran yalnız Widget'lar sayfasını gösterir.
- **Destek erişimi:**
  - İzin listesi: etkin, süresi dolmuş, kaldırılmış.
  - Yeni izin: personel e-postası, kapsam, 1–72 saat, 10–1000 karakter gerekçe; doğrulama kodu yeniden istenir.
  - İzni kaldırma: yalnız etkin izinlerde.
- **Durum mesajı:** kayıttan sonra form saklanan değerlerle yeniden kurulur, mesaj da bu yüzden kayboluyordu. Mesaj artık üst bileşende tutuluyor. Bu sorunu testler yakaladı.
