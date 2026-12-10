# İş durumu, kiralama ve kurtarma

- **Tarih:** 2026-12-10
- **Durum:** Kabul
- **İlgili:** ARC-011, ING-120, Spec 02 §12; issue #35; önceki karar `2026-12-07-is-kuyrugu-taskiq`

## Bağlam
Ingestion işleri worker'da çalışır; taskiq mesajı "en az bir kez" teslim eder. Aynı iş iki kez gelebilir, worker iş ortasında ölebilir, Redis mesajı kaybedebilir. İş durumu panelde görünmeli ve hata metinleri iç ayrıntı taşımamalı.

## Karar
- **Doğruluk kaynağı `jobs` satırı.** Kuyruk yalnız "X işine bak" der (kurum ve iş kimliği).
- **Durum makinesi:**
  - `ingest`: `queued → sniffing → parsing → chunking → scanning → embedding → indexing → done`;
  - `reembed`: `queued → embedding → indexing → done`;
  - `delete`: `queued → indexing → done` (chunk'lar dizinden, dosya depodan çıkar; #45).
  - Bitmemiş her durumdan `failed`; çalışan durumdan `queued` (yeniden deneme). `done` ve `failed` son durumdur.
  - Aynı tablo kodda (`job_states.py`) ve veritabanında (tetikleyici, migration 009) var; bir test ikisini çift çift karşılaştırıyor.
- **Sahiplenme (claim) ve kira:**
  - İşi çalıştırmak, satırı kilitleyip kirayı (`locked_until`) almakla başlar; kira başkasındayken sahiplenme reddedilir.
  - Her sahiplenme `attempts`'i artırır. Bu sayı, sonraki her yazmanın taşıdığı "fencing" belirtecidir: kirası dolmuş ve yerine başkası geçmiş bir worker'ın yazmaları reddedilir, o worker durur.
  - Aşama çalışırken kira arka planda yenilenir; kira kaybedilirse aşama iptal edilir. Yenileme geçici bir veritabanı hatası alırsa bir sonraki turda yeniden denenir; aşama yalnız son başarılı yenilemeden bu yana bir kira süresi geçmişse bırakılır.
  - **Bütün kira zamanları veritabanı saatiyle (`now()`)** hesaplanır, worker'ın kendi saatiyle değil. Saatleri farklı iki makine aynı işi tutamaz.
- **Hatalar:**
  - Aşama kalıcı hata verirse (`JobFailure(kod)`) iş o kodla `failed` olur.
  - Diğer her hata yeniden denenir: iş `queued`'a döner, `locked_until` üstel bekleme kadar ileri alınır (30 sn, 60 sn…, en çok 1 sa).
  - `JOB_MAX_ATTEMPTS` (varsayılan 3) sahiplenme tükenince iş `internal` ile `failed` olur.
  - Yeniden denenen iş yoluna baştan başlar; aşamalar idempotent yazılır.
- **Kurtarma:** worker her 30 sn'de kirası dolmuş ya da 2 dk'dan uzun süredir worker'sız bekleyen bitmemiş işleri kuyruğa yeniden koyar. Gerisine sahiplenme karar verir.
  - Kurtarma döndürdüğü her satırı damgalar (kira temizlenir, `updated_at` şimdi). Böylece iş birikse bile her iş bekleme penceresi başına en fazla bir kez kuyruğa girer.
  - Yeniden deneme ve yeniden sahiplenme, önceki denemenin ilerleme sayaçlarını ve uyarısını siler.
  - Worker kiracı oturumunda çalıştığı için kurumlar arası liste göremez. Bu liste dar bir SECURITY DEFINER fonksiyonundan (`jobs_due`) gelir; fonksiyon yalnız iç kimlikleri döndürür (içerik, ad, durum yok).
- **Hata metinleri:** her kodun TR/EN açıklaması `i18n/messages.py`'de. Yol, kütüphane adı ya da yığın izi içermez (ING-120). Loglarda hata yalnız tür adıyla geçer.
- **Panel:** `GET …/jobs` ve `GET …/jobs/{job}`, her üye. İlerleme alanından yalnız negatif olmayan tam sayı sayaçlar gösterilir.

## Alternatifler
- *taskiq'in yeniden deneme ara katmanı:* yeniden denemeyi kuyruğa bırakır. Kuyruk mesajı kaybolursa iş sonsuza dek `queued` kalır, ayrıca durum iki yerde tutulur.
- *Postgres advisory lock:* bağlantı ömrüne bağlı. Uzun aşamada bağlantıyı tutmak dış beklemede bağlantı tutmama kuralına (async kuralı) aykırı, yanlış sahiplenmeyi de engellemez.
- *Kurtarmayı `justbot_maint` ile yapmak:* worker'a bakım rolünün parolasını vermek demek; dar fonksiyon daha az yetki veriyor.
- *Ayrı zamanlayıcı süreç (taskiq scheduler):* bir servis daha. Kurtarma döngüsü worker içinde ve idempotent, birden çok worker'da aynı anda çalışması zararsız.

## Sonuçlar
- Aşama işleyicileri #36–#45'te `app/workers/tasks.py` içindeki `STAGE_HANDLERS`'a ekleniyor; bir türün aşaması eksikse o türden iş `internal` ile biter (log: `job_stage_missing`).
- API tarafı kuyruğa ekleme (`TaskiqJobQueue`) #36'da yükleme ucuyla bağlanıyor. İş, satırı yazan işlem commit edildikten sonra kuyruğa konuyor. Kuyruğa koyma başarısız olursa kurtarma döngüsü 2 dk içinde işi yakalıyor.
- Ayarlar (`JOB_*`) `.env.example`'da.
