# parser-sandbox: yalnız worker'a açık iç ağ, iş başına taze alt süreç

- **Tarih:** 2026-12-11
- **Durum:** kabul edildi
- **İlgili:** Spec 01 §2 (ARC-010), Spec 02 §1 ING-012, Spec 04 SEC-110; issue #37

## Bağlam
Yüklenen belgeler (PDF, DOCX, HTML, metin) güvenilmez. Ayrıştırıcı kütüphanelerdeki bir açık, ayrıştırmayı yapan süreci ele geçirebilir. Spec ayrıştırmayı API ve worker dışında, "ağsız" bir `parser-sandbox` konteynerine koyuyor: iş başına 120 sn ve 1 GB sınırı var, aşım işi anlaşılır bir kodla `failed` bitiriyor, sistemi etkilemiyor.

Issue iki seçenek bırakıyordu:
- `network_mode: none` ile paylaşılan bir iş klasörü: worker dosyayı yazar, sandbox okuyup JSON yazar;
- iç ağ.

Paylaşılan klasörde, ele geçirilmiş bir ayrıştırıcı klasördeki **başka kurumların** dosyalarını ya da sonuçlarını okuyabilir, değiştirebilir. Eşzamanlı işlerde bu tamamen kapatılamıyor. P3 (kiracı izolasyonu mutlak) bunu kabul etmiyor.

## Karar
- **Ağ:** sandbox yalnız `sandbox` adlı `internal: true` ağda. O ağdaki tek diğer servis worker. İnternet, Postgres, Redis, API ve bulut meta veri adresi sandbox'tan erişilemez; entegrasyon testi (`parser/tests/test_container.py`) her birine bağlantıyı deneyip başarısızlığı doğruluyor (ARC-010 kabulü). Spec 01'deki "ağ yok" ifadesi "dışa çıkışı olmayan, yalnız worker'a açık iç ağ" olarak güncellendi.
- **Protokol:** bağlantı başına tek istek. Önce JSON başlık satırı, ardından belge baytları; yanıt da JSON başlık satırı ve sonuç (`parser/app/protocol.py`). Dosya diske hiç yazılmıyor, paylaşılan birim yok. Sandbox'a monte edilen tek şey 128 MB `tmpfs` `/tmp`.
- **Tek seferde tek iş:** supervisor (`app.server`) bilerek senkron ve sıralı. Sandbox'ta aynı anda tek kurumun tek belgesi bulunuyor. Supervisor bir bağlantıyı yalnız boşken alıyor ve önce `{"v":1,"ready":true}` satırını gönderiyor. İşin süresi worker'da bu satırla başlıyor. Böylece başka bir işin arkasında (ör. yeniden başlayan worker, ikinci worker süreci) beklemek işin süresinden düşmüyor. 10 dakikayı aşan bekleme `ParserUnavailable` olarak yeniden deneniyor. Worker'da süreç başına bir kilit de var.
- **İş başına taze alt süreç (`app.runner`):** her belge yeni bir `python -m app.child` sürecinde ayrıştırılıyor. Sınırlar:
  - `RLIMIT_AS` = 1 GiB (bellek); aşılınca `MemoryError` → `too_large`;
  - duvar saati 120 sn, ardından süreç grubu `SIGKILL` → `parse_timeout`. `RLIMIT_CPU` yedek; `SIGXCPU` da `parse_timeout` sayılıyor;
  - dosya boyutu 64 MiB, açık dosya 64, süreç/iş parçacığı 32, core dump yok;
  - kendi oturumu (süreç grubu birlikte öldürülüyor);
  - ortam boş (yalnız `PATH`, yerel ayar ve iş dizini);
  - 0700 izinli özel geçici dizin, iş sonunda siliniyor;
  - stderr atılıyor;
  - çıktı en çok 64 MiB, aşarsa `too_large`.
- **Kaçakların temizliği:** grubundan kaçan (`setsid`) ve ebeveynini kaybedip PID 1'e bağlanan süreçler her işten sonra öldürülüyor (`PARSER_REAP_STRAYS=1`, yalnız konteynerde). Dışarıdan başlatılan `docker exec` süreçlerine (ebeveyni 0) dokunulmuyor. Çocuk çıktıktan sonra stdout'u tutan bir torun işi bekletemiyor. Supervisor kendini `PR_SET_DUMPABLE=0` ile işaretliyor; aynı kullanıcıdaki bir çocuk ona bağlanamıyor (ptrace). Dinleme portu ömür boyu supervisor'da kalıyor, alt sürece devredilmiyor.
- **Konteyner:**
  - kendi imajı (`parser/Dockerfile`) ve kendi kullanıcısı (uid 10002): süreç sınırı yalnız sandbox süreçlerini sayıyor, backend'in hiçbir dosyası imajda yok;
  - `read_only`, `cap_drop: ALL`, `no-new-privileges`, `init`;
  - `mem_limit`/`memswap_limit` 1536m (1 GiB çocuk + supervisor, takas yok), `pids_limit: 64`, `cpus: 1`;
  - platform ayarlarından ve gizli bilgilerden hiçbiri ortamda yok (testle doğrulanıyor).
- **Worker güvenmiyor:** sandbox'ın yanıtı worker'da da aynı şemayla doğrulanıyor (tek başına surrogate karakter içeren metin dahil reddediliyor; protokol sürümü yalnız tam sayı 1) (`services/content/parsed.py`; sözleşme testi iki kopyayı eşit tutuyor, Hypothesis ile aynı belgeleri kabul/ret ettikleri sınanıyor). İşin sonucu:
  - sandbox'ın kullanıcıya dönük kodu (`parse_timeout`, `too_large`, `encrypted_pdf`…) → `JobFailure(code)`, iş kalıcı olarak `failed` bitiyor;
  - geçersiz yanıt → `internal`;
  - sandbox kendi sınırı + 30 sn içinde yanıt vermezse → `parse_timeout`;
  - sandbox'a ulaşılamaz ya da bağlantı kopar → `ParserUnavailable`: geçici hata, iş geri çekilmeyle yeniden deneniyor, deneme hakkı bitince `internal`.
- **Ayar tutarlılığı:** `PARSER_HOST/PORT/TIMEOUT/MAX_INPUT/MAX_OUTPUT` compose'da hem worker'a hem sandbox'a aynı değerle geçiyor. `UPLOAD_MAX_FILE_BYTES` > `PARSER_MAX_INPUT_BYTES` olan yapılandırma açılışta reddediliyor; aksi halde hiçbir işin ayrıştıramayacağı dosyalar kabul edilirdi.
- **Bellek aşımı kodu:** issue `parse_timeout`/`internal` diyordu. ING-012 "anlaşılır hata kodu" istiyor; bellek sınırını aşan belge için kullanıcıya en anlaşılır kod `too_large` ("belge işlenemeyecek kadar büyük"). Bellek sınırı bir C kütüphanesini `MemoryError` olmadan çökertirse sonuç `internal`.
- **Ayrıştırıcılar:** bu iş yalnız kutuyu kuruyor. Düz metin ayrıştırıcı uçtan uca sınama için var. PDF/OCR (#39), DOCX/HTML/TXT/MD (#41) ve normalizasyon (#38) bu kutunun içine geliyor; parsing aşamasının hatta bağlanması #45'te.

## Alternatifler
- **`network_mode: none` + paylaşılan klasör (issue önerisi):** ağ yüzeyi sıfır, ama ele geçirilmiş ayrıştırıcı paylaşılan birimdeki diğer kurumların dosyalarını görebilir ya da başka işin sonucunu değiştirebilir. İş başına rastgele adlar ve temizlik riski azaltır ama kapatmaz. Reddedildi (kullanıcı kararı, 2026-12-11).
- **Ayrıştırmayı worker içinde ayrı süreçte yapmak:** worker veritabanı ve Redis parolalarını taşıyor, `egress` ağında. ARC-010'a aykırı.
- **Her belge için yeni konteyner:** en güçlü yalıtım, ama worker'a Docker soketi vermek gerekiyor; bu da hostta root demek. Reddedildi.
- **gVisor/seccomp profili:** ek katman olarak değerli; barındırma (OPEN-1) belli olunca yeniden değerlendirilecek.

## Sonuçlar
- Sandbox kapasitesi tek belge/an. Ölçek gerekirse aynı imajdan birden çok sandbox kopyası ve worker başına eşleme (her kopya yine tek iş).
- Sandbox ele geçirilse bile görebildiği yalnız o anki belge; ulaşabildiği yalnız worker'ın açık portları (worker port dinlemiyor).
- CI: `parser` işi limitleri Linux'ta sınıyor; imaj işi sandbox imajını kurup konteyner testlerini (ağ, kullanıcı, limitler, worker → sandbox) koşuyor.
