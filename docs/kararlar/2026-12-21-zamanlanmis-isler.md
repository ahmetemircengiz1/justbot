# Zamanlanmış işler ve saklama (#163)

Tarih: 2026-12-21 · Gereksinimler: OPS-060, OPS-030, SEC-132

## Bağlam

İşçide dokuz ayrı `while True` döngüsü vardı; her işçi kendi kopyasını koşuyordu. İki işçide kümeleme, tarama zamanlaması, önbellek temizliği iki kez çalışıyor; yalnız kullanım toplamanın kendi kilidi vardı. Konuşma saklama silmesi (SEC-132, 90 gün) ve Spec 07 §8'deki günlük temizlik hiç yoktu. Bir işin durduğunu söyleyen bir gösterge de yoktu.

Spec "Postgres advisory lock" diyordu. İşlem kapsamlı kilit, iş süresince bir işlemi açık tutar; kümeleme ve profil işleri bu sırada embedding sağlayıcısını bekler (async kuralı: dış beklemede bağlantı tutulmaz). Oturum kapsamlı kilit ise havuzdaki bağlantıya bağlı kalır, PgBouncer işlem kipinde güvenilmez.

## Karar

- **`scheduled_jobs` kira satırı (migration 032):** iş başına bir satır. Bir işçi işi yalnız kira boşsa (ya da süresi geçmişse) ve son başlangıç aralığın %90'ından eskiyse alır. Tek `INSERT … ON CONFLICT DO UPDATE … WHERE` ile alınır, kısa işlemde. Kira bitince kendi bitiş zamanıyla bırakılır: süresi geçip başkasına geçen kirayı geç biten eski koşu bırakamaz. Kira 10 dk'dır ve iş sürerken üçte birinde yenilenir: ölen işçi işi en çok bir kira süresi bekletir. Koşu sınırında kesilir: aralığın %90'ı, en az 15 dk (saatlik iş 54 dk, sahipsiz dosya taraması 6 saatte bir ve 5,4 sa; günlük temizlikler parça parça çalıştığı için 30 dk). Asılı kalan çağrı işi bir sonraki koşusundan öteye tutmaz. Sınır, sağlıklı ama yavaş bir koşunun alarmı tetikleyemeyeceği kadar kısa olmalı (iki aralık + 15 dk; son başarıdan sonraki koşu bir aralık sonra başlar); aşan tanım başlangıçta reddedilir, test işçinin bütün işlerini denetler. İşçi duyurusu işin güncel aralığını da yazar: aralığı değişen iş, ilk yeni koşusundan önce yanlış alarm vermez. Her alma yeni bir sahip belirteci (`holder`) yazar; yenileme ve bırakma ona göre eşleşir. Alamayan işçi işin bir sonraki zamanına (son başlangıç + tam aralık) kadar uyur: yeniden başlatma günlük işi ileri itmez, birden çok işçi aralığı kısaltmaz. İşler yine idempotent yazılır, çünkü yavaş bir koşunun kirası düşebilir.
- **Bütün periyodik işler zamanlayıcıdan geçer:** kelime dağarcığı, bilgi boşluğu kümeleme, bot profilleri, alan adı kontrolü, kullanım toplama, tarama zamanlaması, duyuru süre dolumu, önbellek temizliği, saklama, sahipsiz dosya taraması, iş kurtarma, kimlik ve iş temizliği. Eski döngü fonksiyonları kaldırıldı.
- **Konuşma saklama (saatlik):** `expires_at`'ı geçen konuşmalar, mesajları, izleri ve değerlendirmeleriyle (cascade) silinir. Kurum kurum, kendi kiracı oturumunda, 500'lük parçalarla. Süresi dolalı 1 saat olmayan konuşma beklenir: o an yazılan cevap yarıda kesilmez. Kullanım toplamları (`usage_daily`) kişisel veri tutmaz ve kalır. Bir kurumun hatası diğerlerini durdurmaz; koşu başarısız sayılır.
- **Günlük temizlik:** süresi 30 günden önce dolmuş oturumlar ve davetler (`purge_expired_identity`, SECURITY DEFINER, yalnız kiracısız oturum; sahip rolü yalnız bu satırları silebilir). Bitmiş ve 90 günden eski işler silinir; bir yayın kapısı koşusunun ya da tarama hedefinin gösterdiği iş kalır.
- **Sağlık göstergesi:** `/metrics` her taramada iş başına son başarıyı ve aralığı okur (etiket `name`; `job` Prometheus'un kendi etiketi). `ScheduledJobStale` (P2): üç aralık + 15 dk başarı yok ya da hiç kayıt okunmuyor. Her işçi koştuğu işleri 5 dk'da bir "görüldü" diye işaretler; 7 gündür hiçbir işçinin işaretlemediği iş (sağlayıcısı kapatılmış) metriklerden düşer. Takılı ama hâlâ kayıtlı iş düşmez, alarm sürer; bütün işçiler kapalıysa 7 gün boyunca hiçbir satır düşmez.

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

## Ek inceleme 2: 5 bulgu, düzeltildi

- Asılı koşu kirasını sonsuza dek yeniliyordu: koşu `timeout`'ta (30 dk) kesilir (test).
- Takılı iş 7 gün sonra metriklerden düşüp alarmı susturuyordu: düşme artık "hiçbir işçi bu işi koşmuyor" demek (`seen_at`, işçinin duyurusu), son başlangıç değil (test).
- İptal edilen yenileme işlenmişse bırakma eşleşmiyordu: kira bitiş zamanı yerine koşu başına `holder` belirteci.
- Reddedilen işçinin 5 dk'lık yeniden denemesi işi aralığın %90'ında koşturuyordu: bir sonraki zamana kadar uyur (test: ikinci çalışma tam aralıktan önce yok).
- 2 dk'lık kira aç kalan bağlantı havuzunda kaçabilirdi: 10 dk.

## Ek inceleme 3: 2 bulgu, düzeltildi

- Gecikmiş ama kirası tutulan işte reddedilen işçi saniyede bir soruyordu: kiranın sonuna kadar (en çok bir aralık) bekler (test).
- Tek 30 dk sınırı uzun işleri her seferinde kesiyordu: sınır iki aralıktan kısa olmaz, sahipsiz dosya taraması 6 sa.

## Ek inceleme 4: 2 bulgu, düzeltildi

- İki aralıklık sınır asılı günlük işi 48 sa tutuyordu: sınır 15 dk (uzun işlere kendi sınırı); işler parça parça ilerlediğinden kesilen koşu bir sonrakinde sürer.
- Sahipsiz dosya taramasının sınırı alarm penceresini aşıyordu: tarama 6 saatte bir, sınır 3 sa; sınırın alarm penceresi içinde kalması kodda zorunlu ve testli.

## Ek inceleme 5: 5 bulgu; 4'ü düzeltildi, 1'i kabul

- Alarm denetimi üç aralığa göreydi; son başarıdan sonra bir aralık bekleme var: sınır iki aralık + 15 dk.
- Sabit 15 dk sınırı, parça parça ilerlemeyen işleri (kullanım toplama, sahipsiz dosya taraması) her seferinde kesip hiç bitirmeyebilirdi; birikmiş saklama silmesini başarısız sayıyordu: varsayılan sınır aralığın %90'ı.
- Aralık yalnız başarılı almada güncelleniyordu, aralığı büyüyen iş saatlerce yanlış alarm verirdi: işçi duyurusu aralığı da yazar (test).
- **Kabul:** kullanım toplama kesilirse baştan başlar (kaldığı yerden sürmez). Bir geçişin 54 dk'yı aşması gerçek bir kapasite sorunudur ve alarm vermesi doğrudur; o gün geldiğinde geçiş kurum kurum sürdürülebilir hale getirilir.

## Ek inceleme 6: 1 bulgu, düzeltildi

- Varsayılan sınır asılı günlük temizliği 21,6 sa tutardı: günlük temizliklerin kendi sınırı 30 dk (test). (Ek inceleme 4'teki genel 15 dk sınırı Ek inceleme 5'te bu kurala döndü.)

## Ek inceleme 7: 2 bulgu, düzeltildi

- Büyük birikimde 30 dk'da kesilen temizlik her gün başarısız sayılıp yanlış alarm verirdi: saklama ve temizlikler kendi zaman bütçesinde (40 / 20 dk, iş sınırının içinde) kendiliğinden durur ve başarılı sayılır; birikim günler içinde erir (test).
- Hep aynı sırada gezilen kurumlarda öndeki büyük birikim arkadakileri aç bırakıyordu: her geçişte kurum sırası rastgele.

## Ek inceleme 8: 1 bulgu, düzeltildi

- Bütçesi biten geçiş kalan işi sessizce bırakıyordu; erimeyen birikim (saklamada SEC-132 aşımı) görünmezdi: bütçesi biten geçiş `Partial` döner, iş `backlog_since` ile işaretlenir, tam biten geçiş işareti kaldırır; `/metrics` gösterir, bir gün süren birikim `ScheduledJobBacklog` (P2) alarmı verir; her yarım geçiş `scheduled_job_budget_spent` loglar (testler).

## Ek inceleme 9: 2 bulgu, düzeltildi

- Günlük işte bir gün eşiği, birikimi bir sonraki geçişte eriyecek işi de çaldırabilirdi: eşik iki aralık (en az bir gün) + 1 sa (promtool testi: günlük iş çalmaz, saatlik çalar).
- Bitmiş ama süre sınırını az geçmiş geçiş yarım sayılıyordu: yarım yalnız bir döngü süre yüzünden durduysa ya da kurum atlandıysa.

## Ek inceleme 10: bulgu yok
