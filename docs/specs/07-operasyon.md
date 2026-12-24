# Spec 07 — Operasyon: Dağıtım, Gözlemleme, Yedekleme, Olaylar, Maliyet

> Durum: **Taslak v1** · 2026-12-06 · Üst: Spec 00, 01, 04
> Kararların çoğu **[D]**. Sunucu yeri ve sağlayıcı **AÇIK (OPEN-1)**: mimari taşınabilir olduğu için bu spec sağlayıcıdan bağımsız yazıldı.

## 1. Ortamlar

| Ortam | Amaç | Veri |
|---|---|---|
| `local` | Geliştirme (`docker compose` + dev katmanı, kod bağlama) | Sentetik + açık YTÜ belgeleri |
| `staging` | Sürüm adayının doğrulanması, yayın kapısı ve canlı değerlendirme denemeleri | Sentetik + açık belgeler |
| `prod` | Kurumlar | Gerçek |

- **OPS-001 (MUST)** Ortamlar aynı imajları kullanır; fark yalnız yapılandırmadadır. `prod` secret'ları başka ortamda kullanılmaz.
- **OPS-002 (MUST)** Yerel makinede veri silen komutlar (`docker compose down -v`, `system/volume prune`) kural dosyasında yasaktır; temizlik yalnız build cache ve etiketsiz imajlar.

## 2. Barındırma (AÇIK — OPEN-1)

Masadaki öneri (ekip arkadaşıyla görüşülecek): aşama 1 AB'de tek VPS + Cloudflare; aşama 2 ücretli kurumlar için Türkiye'de veri merkezi; Postgres Docker içinde kendimiz + otomatik şifreli yedek. Karar verilince bu bölüm ve karar kaydı güncellenir. Diğer açık sorular: managed vs. kendi DB, aylık bütçe tavanı (sunucu + Gemini), disk şifrelemesi.

- **OPS-010 (MUST)** Hangi sağlayıcı seçilirse seçilsin: sunucunun gerçek IP'si yalnız Cloudflare IP aralıklarından 80/443 kabul eder; SSH yalnız anahtarla, parola girişi kapalı, root girişi kapalı, IP allowlist veya WireGuard arkasında; otomatik güvenlik güncellemeleri açık; zaman NTP ile eşitli.
- **Not:** Repo yolu ASCII olmayan karakter (`İ`) içeriyor; Docker bağlama ve bazı araçlarda sorun çıkarsa repo ASCII bir yola taşınır (geliştirme ortamı notu).

## 3. Dağıtım hattı

- **OPS-020 (MUST)** Sürüm tek kaynaktan (`VERSION`, SemVer); sürüm **dağıtıma** kesilir, merge'e değil. `CHANGES.md` `## Yayımlanmamış` bölümü sürüm başlığına dönüşür.
- **OPS-021 (MUST)** Akış: etiket `vX.Y.Z` → GitHub Actions: tam test suite (DB dahil) + güvenlik tarayıcıları → imajlar (api, worker, parser, reranker, panel+widget statik) → SBOM + trivy → registry'ye digest ile → `staging`'e dağıtım + duman testi → elle onay → `prod`'a dağıtım. **Tam suite kırmızıysa imaj oluşmaz.**
- **OPS-022 (MUST)** Dağıtım adımları: yedek kontrol noktası → `alembic upgrade head` (ayrı `justbot_owner` rolüyle, ileri uyumlu migration'lar: önce ekle, sonra kullan, en son kaldır) → yeni konteynerler → `/health/deep` yeşil → eski konteynerler kapatılır. Sağlık kontrolü başarısızsa otomatik geri dönüş (önceki digest).
- **OPS-023 (MUST)** Geri dönüş tek komut (önceki sürüm etiketi); migration'lar geriye dönük uyumlu olduğu için şema geri alınmadan uygulama geri alınabilir.
- **OPS-024 (MUST)** Model veya prompt sürümü değişikliği bir **sürüm** gibi ele alınır: canlı değerlendirme (sorularak) + karar kaydı + `CHANGES.md` satırı.

## 4. Sağlık uçları

- `GET /health` (`# PUBLIC ENDPOINT`) — süreç canlı.
- `GET /health/deep` (yalnız iç ağ / izleme) — Postgres, Redis, reranker, kuyruk gecikmesi, LLM devre kesici durumu, disk doluluğu.

## 5. Gözlemleme [D]

### 5.1 Loglar
- **OPS-030 (MUST)** Yapılandırılmış JSON log, alanlar: `ts, level, event, request_id, institution_id (iç kimlik), bot_id, route, status, duration_ms` + olaya özgü alanlar. Kullanıcı metni **loglanmaz** (yalnız maskeli izler DB'de). Merkezi redaksiyon filtresi anahtar, token, e-posta, IP'yi temizler (IP yalnız hash'li).
- **OPS-031 (MUST)** Log saklama 30 gün, döndürmeli; hata logları 90 gün.

### 5.2 Metrikler (Prometheus)
- İstek: oran, hata oranı, gecikme histogramları (rota bazında).
- RAG aşamaları: her aşama süresi histogramı (RAG-001), TTFT, pipeline j dağılımı, önbellek isabeti, ret nedenleri, `replace` (dayanak ihlali) sayısı, rerank atlama, bozulma modu.
- Güvenlik: guard bayrakları (kategori bazında), canary/sızıntı olayları, limit aşımları, giriş hataları, 2FA hataları, anahtar iptalleri.
- Maliyet: token girdi/çıktı, mikro-USD (kurum/bot), bütçe doluluğu.
- Ingestion/tarama: kuyruk derinliği, iş süreleri, hata kodları, tarama değişiklik sayıları.
- Altyapı: CPU, RAM, disk, Postgres bağlantı havuzu, Redis bellek, konteyner yeniden başlatmaları.
- **OPS-032 (MUST)** Metrik etiketlerinde yüksek kardinaliteli veya kişisel değer (kullanıcı kimliği, soru metni) yoktur; kurum/bot kimlikleri iç kimliklerdir.

### 5.3 Panolar (Grafana)
Genel bakış · RAG kalitesi ve gecikme · Güvenlik · Maliyet ve bütçe · Ingestion/tarama · Altyapı. Panolar repoda JSON olarak sürümlenir.

### 5.4 Alarmlar (Alertmanager → e-posta + mesajlaşma kanalı)

| Alarm | Koşul | Önem |
|---|---|---|
| API çöktü | `/health` 2 dk başarısız | P1 |
| Hata oranı | 5xx > %2, 5 dk | P1 |
| Canary/prompt sızıntısı | ≥ 1 olay | P1 |
| Kiracı izolasyon testi (saatlik sentetik) | başarısız | P1 |
| LLM devre kesici açık | > 2 dk | P2 |
| TTFT p95 | > 2,5 sn, 15 dk | P2 |
| Dayanak ihlali (`replace`) oranı | > %5, 1 sa | P2 |
| Bütçe | kurum %80 / platform günlük %80 | P2 |
| Saldırı sinyali sıçraması | normalin 5 katı | P2 |
| Yedekleme başarısız | son başarılı yedek > 26 sa | P2 |
| Disk | > %80 | P2 |
| Tarama hataları | bir hedefte 3 ardışık başarısız koşu | P3 |
| Alan adı doğrulaması düştü | — | P3 |

- **OPS-033 (MUST)** Saatlik **sentetik kontroller** (staging ve prod'da, sahte kurum): uçtan uca sohbet (önbellekli, düşük maliyetli soru), kiracı izolasyonu sondası, güvenlik başlıkları kontrolü.

## 6. Dış sağlayıcı yönetimi

- **OPS-040 (MUST)** Gemini API anahtarı (OPEN-4) yalnız sunucu secret'ında; ayrı anahtarlar: `staging`, `prod`, `eval`. Sağlayıcı konsolunda harcama sınırı ve uyarısı ayarlanır (uygulama içi kotaya ek).
- **OPS-041 (MUST)** Model kimlikleri tam sürümle sabittir; sağlayıcının kullanımdan kaldırma duyuruları takip edilir (takvim notu + issue); geçiş OPS-024 ile yapılır.
- **OPS-042 (MUST)** Sağlayıcı hız sınırları (RPM/TPM) yapılandırmada tutulur ve LP kapasite parametresi Kⱼ ile kota defterine girdi olur.

## 7. Yedekleme ve kurtarma

- **OPS-050 (MUST)** Postgres: günlük tam yedek + sürekli WAL arşivleme (`wal-g` veya `pgBackRest`) → farklı lokasyondaki S3 uyumlu nesne deposu, **istemci tarafı şifreli** (age/libsodium; anahtar sunucu dışında da saklanır). Nesne deposundaki yüklenen dosyalar da aynı politikayla yedeklenir.
- **OPS-051 (MUST)** Hedefler: **RPO ≤ 15 dk**, **RTO ≤ 4 sa**. Saklama: 7 günlük + 4 haftalık + (35 günü aşmayacak şekilde; SEC-132 ile uyumlu).
- **OPS-052 (MUST)** **Aylık geri yükleme provası:** son yedekten boş bir ortama geri yükleme, `alembic current` + satır sayısı + rastgele 20 chunk aranabilirlik kontrolü; sonuç `docs/runbooks/restore-log.md`'ye yazılır. Prova yapılmamış yedek yok sayılır.
- **OPS-053 (MUST)** Redis kalıcı veri tutmaz (önbellek, limit sayaçları, kuyruk); kuyruktaki işlerin kaynağı DB'deki `jobs` tablosudur, Redis kaybında işler yeniden kuyruğa alınır.

## 8. Zamanlanmış işler (worker)

| İş | Sıklık |
|---|---|
| Duyuru bölümü taraması / genel tarama | 6 sa / haftalık (ING-090) |
| Alan adı doğrulama kontrolü | 30 gün |
| Duyuru süre dolumu (pasifleştirme) | Saatlik |
| Konuşma saklama silmesi (90 gün) | Günlük |
| `usage_daily` toplama, maliyet raporu | Saatlik |
| Bilgi boşluğu kümeleme | Saatlik |
| Bot profil vektörü yenileme | İçerik sürümü değişince |
| Denetim kaydı zincir doğrulaması | Günlük |
| Süresi dolan anahtar/oturum/davet temizliği | Günlük |
| Sentetik kontroller | Saatlik |

- **OPS-060 (MUST)** Zamanlanmış işler idempotenttir ve çoklu worker'da aralık başına tek kez çalışır: Postgres'te iş başına bir kira satırı (`scheduled_jobs`, süreli kira + son başlangıç); son başarı `/metrics`'te, üç aralık başarısızlık alarm (`ScheduledJobStale`). Karar: `docs/kararlar/2026-12-21-zamanlanmis-isler.md`.

## 9. Olay müdahalesi

- **OPS-070 (MUST)** Önem seviyeleri: **P1** (veri sızıntısı, prompt/kiracı sızıntısı, tam kesinti) — 15 dk içinde müdahale; **P2** (kısmi bozulma, bütçe/maliyet anomalisi) — 2 sa; **P3** — iş günü.
- **OPS-071 (MUST)** Runbook'lar (`docs/runbooks/`): LLM kesintisi · Postgres çökmesi / geri yükleme · Redis kaybı · `sk_` anahtar sızıntısı (iptal, kuruma bildirim, kullanım incelemesi) · prompt/canary sızıntısı (botu duraklat, iz incelemesi, saldırı setine ekle, prompt düzeltmesi + canlı test) · kiracı sızıntısı şüphesi (P1, ilgili uçları kapat, kurumlara 24 sa içinde bildirim — SEC-136) · maliyet patlaması (kurum/bot duraklatma, limit sıkılaştırma) · zararlı içerik yayını (botu duraklat, kaynağı karantinaya al) · alan adı doğrulama kaybı.
- **OPS-072 (MUST)** Her P1/P2 için suçlamasız olay sonrası değerlendirme (`docs/olaylar/`): zaman çizelgesi, kök neden, kalıcı önlem (test/kural olarak).
- **OPS-073 (MUST)** Acil durdurma anahtarları (panel ve platform): bot duraklat, widget duraklat, kurum askıya al, platform genelinde "yalnız-arama modu" (LLM kapalı).

## 10. Maliyet yönetimi

- **OPS-080 (MUST)** Kurum ve bot bazında günlük token/maliyet raporu (`usage_daily`), panelde gösterge ve aylık özet e-postası (Owner).
- **OPS-081 (MUST)** Birim ekonomisi izlenir: soru başına ortalama maliyet, önbellek isabet oranı, LLM'siz ret oranı (RAG-050) — LP modelinin cᵢⱼ ve hᵢ parametreleri bu ölçümlerden güncellenir.
- **OPS-082 (SHOULD)** Aylık altyapı maliyeti (sunucu, yedek deposu, alan adı, Cloudflare) `docs/maliyet.md`'de; kurum başına maliyet ve fiyatlandırma çalışmasına girdi.

## 11. Süreç araçları (sinefil'den, bu projeye uyarlanmış)

- **OPS-090 (MUST)** Script'ler: `check_rules.py` (kural kapısı), `verify_local.py` (pre-push yerel suite), `security_surface.py` (güvenlik sınıfı eşlemesi), `pr_review_gate.py` (PR gövdesi bölümleri), `ci_scope.py` (değişikliğin gerektirdiği CI işleri; şüphede hepsi), `claude_check_hook.py` (Claude Code kancası), `ci_health.py` (CI izleme).
- **OPS-091 (MUST)** Skill'ler (`.claude/skills/`, İngilizce): `pr-flow`, `issue-protocol`, `decision-record`, `security-check`, `perf-measurement`, `code-catalog`, `project-brain`, `release`, `browser-verification`, `eval-run` (canlı değerlendirme akışı ve "koşmak ister misiniz?" sorusu), `planner`.
- **OPS-092 (MUST)** Sinefil'e özgü parçalar alınmaz: Mac runner / CI kuyruğu / bekçi, iOS-mobil eşitliği, TestFlight, 4 kişilik sahiplik dosyası.
