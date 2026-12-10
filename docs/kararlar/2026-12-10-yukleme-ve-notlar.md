# Dosya yükleme, not kaynağı ve orijinal indirme

- **Tarih:** 2026-12-10
- **Durum:** Kabul
- **İlgili:** ING-010, ING-011, ING-054, SEC-070, SEC-071, SEC-072, API-003; issue #36

## Bağlam
Panelden belge yükleme ve kurum notu ekleme, ingestion hattının ilk adımı. Spec, gövdenin kimlik ve rol kontrolünden **sonra**, akışla okunmasını; türün baytlardan belirlenmesini; DOCX için ZIP bombası sınırlarını ve kurum başına kotayı istiyor. FastAPI, rotada tanımlı gövdeyi (JSON ya da multipart) bağımlılıkları çözmeden **önce** okuyor. Bu yüzden ek bir önlem yoksa kimliksiz bir istemci bile sunucuya istediği kadar veri okutabiliyordu. Uygulamada genel bir gövde sınırı da yoktu.

## Karar
- **Ham gövde, multipart yok:** panel yükleme ucu (`POST …/bots/{bot}/sources/files`) gövdeyi ham bayt olarak alıyor. Dosya adı `X-Filename` başlığında, yüzde kodlu UTF-8 olarak geliyor. Rota gövde parametresi tanımlamıyor; gövde ancak `Editor` bağımlılığı geçtikten ve servis botu, kotayı ve hız sınırını kontrol ettikten sonra okunuyor. Multipart ayrıştırıcı bağımlılığı (`python-multipart`) eklenmedi; saldırı yüzeyi küçük kaldı. `/v1` kurum API'sindeki multipart yükleme (Spec 05) aynı servis çekirdeğini akışlı bir ayrıştırıcıyla kullanacak.
- **Genel gövde sınırı:** saf ASGI `BodyLimitMiddleware`. JSON gövdeleri en çok 1 MiB, yükleme ucu en çok dosya sınırı kadar. `Content-Length` sınırı aşıyorsa hiç okumadan 413; bildirilmemişse (chunked) gelirken sayılıyor ve sınırda kesiliyor.
- **Boyut ve kota:**
  - dosya başına 25 MiB (`UPLOAD_MAX_FILE_BYTES`); akış sırasında uygulanıyor, aşılınca 413 `payload_too_large`;
  - kurum başına toplam 2 GiB (`INSTITUTION_STORAGE_QUOTA_BYTES`); saklanan her sürüm sayılıyor;
  - akış başlamadan önce kalan kota sınır olarak kullanılıyor, kayıt sırasında kurum satırı kilitliyken yeniden kontrol ediliyor. Eşzamanlı iki yükleme kotayı aşamıyor; reddedilenin baytları siliniyor (409 `storage_quota_exceeded`);
  - gövdenin tamamı için süre sınırı 300 sn (`UPLOAD_TIMEOUT_SECONDS`, 408 `request_timeout`);
  - kullanıcı başına dakikada 30 yükleme/not (`UPLOAD_RATE_PER_MINUTE`, 429).
- **Tür baytlardan (`services/content/sniff.py`):** akış sırasında ilk 8 KiB, son 1 MiB ve artımlı UTF-8 kontrolü tutuluyor; dosyanın tamamı bellekte tutulmuyor.
  - **PDF:** 0. baytta `%PDF-1.0`…`%PDF-2.0` başlığı ve son 1 KiB içinde `%%EOF`.
  - **DOCX:** ZIP merkez dizini kuyruktan okunuyor. ING-011 sınırları: ≤ 2.000 girdi, ≤ 100 MB açılmış, girdi başına ≤ 100:1. Sıkıştırılmış boyutların toplamı dosyadan küçük olduğu için girdi başına sınır dosya geneli için de geçerli. Ayrıca reddedilenler:
    - iç içe arşiv (ad uzantısına göre), makro (`vbaProject.bin`), şifreleme, ZIP64, çok diskli arşiv;
    - üst üste binen girdiler, arşivden önce ya da sonra fazladan veri;
    - güvensiz ya da tekrar eden girdi adları;
    - Word parçaları (`[Content_Types].xml`, `word/document.xml`) eksikse.
  - **Metin:** geçerli UTF-8; sekme, satır sonu ve form besleme dışında kontrol karakteri yok. HTML belge gibi başlıyorsa ya da `.html`/`.htm` adlı olup etiket içeriyorsa HTML sayılıyor; böylece gizli öğeleri atan HTML ayrıştırıcısından geçiyor (ING-023). Markdown yapısı ya da adı varsa MD, yoksa TXT.
  - **Ad kontrolü:** uzantı varsa bayt ailesiyle uyuşmalı (`.pdf` adlı HTML reddediliyor). Bilinmeyen uzantı ve `.docm` reddediliyor. Uzantı türü hiçbir zaman tek başına belirlemiyor.
  - **Ret kodları:** 415 `unsupported_type`, 422 `archive_bomb`, 422 `empty_document`. Reddedilen yüklemenin baytları depodan siliniyor, veritabanına hiçbir şey yazılmıyor.
- **Açarak kontrol (`inspect_docx`):** merkez dizindeki boyutlar yalan olabilir. Bu yüzden her girdi kendi yerel başlığından okunup açılıyor. Açılan çıktı bildirilen boyutla sınırlı; aşarsa bomba sayılıyor. Ayrıca:
  - CRC doğrulanıyor;
  - içerikte arşiv imzası aranıyor;
  - yerel başlık ile dizin karşılaştırılıyor;
  - `[Content_Types].xml` içinde makro ya da şablon ana türü varsa belge reddediliyor.

  Bu kontrol dosyanın tamamını istediği için API'de değil, worker'ın `sniffing` aşamasında koşacak. Aşamanın bağlanması #45'te (uçtan uca hat); fonksiyon ve bomba fixture'ları bu issue'da test ediliyor.
- **Kayıt:** kurum satırı kilitliyken rol yeniden okunuyor. Kaynak (dosya: kademe 2, not: kademe 1), belge, sürüm 1 (`current_version_id`) ve `queued` ingest işi tek transaction'da yazılıyor; iş commit'ten sonra kuyruğa veriliyor. Kuyruğa verme başarısız olursa yanıt yine 201; kurtarma döngüsü işi en geç `JOB_IDLE_REQUEUE_SECONDS` sonra kuyruğa koyuyor. API taskiq broker'ını yaşam döngüsünde başlatıyor; testlerde bellek içi kaydedici kuyruk kullanılıyor.
- **Mükerrer:** aynı bayt dizisi aynı botta zaten dosya olarak varsa (başarısız sürüm hariç) 409 `duplicate_document`. Gereksiz embedding maliyeti önleniyor (P5).
- **Kişisel veri uyarısı (ING-054):** T.C. kimlik no (iki kontrol hanesi) ve IBAN (mod 97, TR için 26 karakter) yalnız sağlama toplamı tutan eşleşmeler. Metin dosyalarında akış sırasında, notlarda kayıtta taranıyor. Sonuç ret değil uyarı: yanıtta `warnings[].code = personal_data` (TR/EN metin), sürümün `quality` alanında tür listesi, denetim kaydında yalnız `personal_data: true`. Eşleşen değer hiçbir yerde saklanmıyor ya da loglanmıyor. PDF/DOCX metni ayrıştırmadan sonra var; onların uyarısı iş uyarısı olarak #45'te.
- **Not alt kümesi:** başlık ≤ 300, gövde ≤ 20.000 karakter. Kontrol, görünmez ve yön karakterleri yok.
  - Ham HTML (etiket, yorum, otomatik bağlantı) ve görsel yok.
  - Bağlantılar (satır içi ve referans) yalnız `http(s)`, `mailto`, `tel`.
  - Not da dosya gibi nesne deposuna yazılıyor (`content_type = note`), aynı hattan geçiyor.
- **İndirme (SEC-072):** `GET …/bots/{bot}/documents/{doc}/original`, her üye (görüntüleme yetkisi).
  - Başlıklar: `Content-Disposition: attachment` (ASCII yedek ad + `filename*` UTF-8), `nosniff`, `Content-Security-Policy: default-src 'none'; sandbox; …`, `Cross-Origin-Resource-Policy: same-origin`, `no-store`.
  - PDF `application/pdf`, DOCX kendi türüyle; TXT/MD/HTML/not `text/plain; charset=utf-8`. HTML asla `text/html` dönmüyor.
  - Dosya adı yalnız görüntü bilgisi; başlığa yüzde kodlanarak giriyor, başlık enjeksiyonu yok.

## Alternatifler
- *Multipart + `UploadFile`:* FastAPI gövdeyi bağımlılıklardan önce okuyup geçici dosyaya yazıyor. Bu, ING-010'u ihlal ediyor; kök dosya sistemi de salt okunur. Ek bağımlılık getiriyor.
- *Yüklemede tüm DOCX'i belleğe alıp açarak kontrol:* eşzamanlı yüklemelerde 25 MB × N bellek. Merkez dizin kontrolü yükleme anında yeterli bir ilk kapı; gerçek açma, eşzamanlılığı sınırlı worker'da yapılıyor.
- *Uzantıyı tür kaynağı saymak:* ING-011 yasaklıyor.
- *Kişisel veri bulununca reddetmek:* ING-054 uyarı istiyor; kurum içeriği kamuya açık bilgi sayılıyor.

## Sonuçlar
- API-003'e yeni kodlar: `archive_bomb`, `empty_document`, `storage_quota_exceeded`, `duplicate_document`, `request_timeout`.
- #45: worker `sniffing` aşaması `inspect_docx`'i ve metin yeniden kontrolünü koşacak. Kişisel veri uyarısı PDF/DOCX için iş uyarısı olacak. Yeniden yükleme yeni sürüm açacak. Belge listesi ucu eklenecek. Reddedildikten sonra silinemeyen ya da istek iptal edilince kalan sahipsiz nesneler için süpürme işi eklenecek.
- #41: Markdown/TXT ayrıştırıcısı satır içi HTML'yi güvenilmez saymalı (etiketleri ve gizli öğeleri atmalı); not alt kümesi bunu notlar için zaten engelliyor, dosyalar için engellemiyor.
- Kota rakamı ve hız sınırı OPEN-2 ile birlikte gözden geçirilebilir; yapılandırmada.
