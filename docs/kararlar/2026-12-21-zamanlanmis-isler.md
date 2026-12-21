# Zamanlanmış işler ve saklama (#163)

Tarih: 2026-12-21 · Gereksinimler: OPS-060, OPS-030, SEC-132

## Bağlam

İşçide dokuz ayrı `while True` döngüsü vardı; her işçi kendi kopyasını koşuyordu. İki işçide kümeleme, tarama zamanlaması, önbellek temizliği iki kez çalışıyor; yalnız kullanım toplamanın kendi kilidi vardı. Konuşma saklama silmesi (SEC-132, 90 gün) ve Spec 07 §8'deki günlük temizlik hiç yoktu. Bir işin durduğunu söyleyen bir gösterge de yoktu.

Spec "Postgres advisory lock" diyordu. İşlem kapsamlı kilit, iş süresince bir işlemi açık tutar; kümeleme ve profil işleri bu sırada embedding sağlayıcısını bekler (async kuralı: dış beklemede bağlantı tutulmaz). Oturum kapsamlı kilit ise havuzdaki bağlantıya bağlı kalır, PgBouncer işlem kipinde güvenilmez.

## Karar

- **`scheduled_jobs` kira satırı (migration 032):** iş başına bir satır. Bir işçi işi yalnız kira boşsa (ya da süresi geçmişse) ve son başlangıç aralığın %90'ından eskiyse alır. Tek `INSERT … ON CONFLICT DO UPDATE … WHERE` ile alınır, kısa işlemde. Kira bitince kendi bitiş zamanıyla bırakılır: süresi geçip başkasına geçen kirayı geç biten eski koşu bırakamaz. Kira kısadır (2 dk) ve iş sürerken üçte birinde yenilenir: ölen işçi işi en çok bir kira süresi bekletir. Alınamayan iş bir aralık değil en çok 5 dk sonra yeniden denenir; yeniden başlatma günlük işi bir gün ileri itmez. İşler yine idempotent yazılır, çünkü yavaş bir koşunun kirası düşebilir.
- **Bütün periyodik işler zamanlayıcıdan geçer:** kelime dağarcığı, bilgi boşluğu kümeleme, bot profilleri, alan adı kontrolü, kullanım toplama, tarama zamanlaması, duyuru süre dolumu, önbellek temizliği, saklama, sahipsiz dosya taraması, iş kurtarma, kimlik ve iş temizliği. Eski döngü fonksiyonları kaldırıldı.
- **Konuşma saklama (saatlik):** `expires_at`'ı geçen konuşmalar, mesajları, izleri ve değerlendirmeleriyle (cascade) silinir. Kurum kurum, kendi kiracı oturumunda, 500'lük parçalarla. Süresi dolalı 1 saat olmayan konuşma beklenir: o an yazılan cevap yarıda kesilmez. Kullanım toplamları (`usage_daily`) kişisel veri tutmaz ve kalır. Bir kurumun hatası diğerlerini durdurmaz; koşu başarısız sayılır.
- **Günlük temizlik:** süresi 30 günden önce dolmuş oturumlar ve davetler (`purge_expired_identity`, SECURITY DEFINER, yalnız kiracısız oturum; sahip rolü yalnız bu satırları silebilir). Bitmiş ve 90 günden eski işler silinir; bir yayın kapısı koşusunun ya da tarama hedefinin gösterdiği iş kalır.
- **Sağlık göstergesi:** `/metrics` her taramada iş başına son başarıyı ve aralığı okur (etiket `name`; `job` Prometheus'un kendi etiketi). `ScheduledJobStale` (P2): üç aralık + 15 dk başarı yok ya da hiç kayıt okunmuyor. 7 gündür (ve üç aralıktır) başlatılmayan satır artık hiçbir işçinin koşmadığı iştir (sağlayıcısı kapatılmış): metriklerden düşer, alarm takılı kalmaz.

## Spec 07 §8 listesi

| İş | Nerede |
|---|---|
| Tarama, duyuru süre dolumu, alan adı, kümeleme, `usage_daily`, profil, saklama, oturum/davet temizliği | işçi zamanlayıcısı |
| Denetim zinciri doğrulaması | `manage.py audit-verify` (çapa dosyası veritabanı dışında; `docs/runbooks/denetim-zinciri-dogrulama.md`), sunucu zamanlayıcısıyla |
| Yedek, WAL durumu | sunucu zamanlayıcıları (#158) |
| Sentetik kontroller | açık: dış izleme gerekir, barındırma kararıyla (OPEN-1) birlikte |

## Alternatifler

- **Advisory lock:** yukarıdaki nedenlerle; ayrıca son başarıyı kaydetmez.
- **Tek işçi zamanlayıcısı (ayrı konteyner):** tek hata noktası; ölürse bütün işler durur, gösterge yine gerekir.
- **Taskiq zamanlayıcısı:** Redis'e bağlı; Redis kaybında (OPS-053) işler hem durur hem tekrarlanabilir.

## Sonuçlar

- Yeni bir periyodik iş `Job(...)` olarak eklenir, kendiliğinden tekil çalışır ve alarm kapsamına girer.
- Saklama silmesi geri dönüşsüzdür; yedeklerden en geç 35 günde düşer (OPS-051).
- Testler: `test_scheduled_jobs.py` (eşzamanlı iki işçi, beş işçi aynı anda, kira devri, hata, iptal, metrik, kiracı oturumu), `test_retention.py`, `test_cleanup.py` (idempotent, kiracı izolasyonu).

## Ek inceleme 1: 3 bulgu, düzeltildi

- Reddedilen alma tam aralık bekliyordu; günlük işler sık dağıtımda hiç koşmayabilirdi: en çok 5 dk sonra yeniden denenir (test).
- 30 dk'lık sabit kira, ölen işçide 10 sn'lik işleri bile 30 dk durduruyordu: 2 dk kira, iş sürerken yenilenir (test).
- Artık kayıtlı olmayan işin satırı alarmı sonsuza dek çaldırırdı: 7 gün başlatılmayan satır metriklerden düşer, seriler her taramada yeniden kurulur (test).
