# Spec 00 — Anayasa ve Kapsam

> Durum: **Taslak v1** · Tarih: 2026-12-06 · Kod adı: **justbot** (geçici)
> Bu dosya diğer tüm spec'lerin üstündedir. Bir spec bununla çelişirse bu dosya kazanır; çelişki bir karar kaydıyla çözülür.

## 1. Ürün tanımı

justbot, üniversitelerin bilgi işlem ve birim ekiplerinin **kendi belgelerinden** (yönetmelik, yönerge, SSS, duyuru) kısa sürede **kaynak gösteren, uydurmayan** sohbet botları oluşturup bunları web sitelerine, sistemlerine ve mobil uygulamalarına yerleştirmesini sağlayan çok kiracılı (multi-tenant) bir RAG platformudur.

- **Müşteri:** üniversite (kurum). **Yönetici kullanıcı:** kurum personeli (bilgi işlem, öğrenci işleri, birimler). **Son kullanıcı:** öğrenci, aday, personel, ziyaretçi (anonim).
- **Değer önerisi:** tekrar eden bilgi taleplerini (öğrenci işleri çağrıları, e-postalar) azaltmak; doğru, kaynaklı ve 7/24 cevap.
- **Akademik çerçeve:** YTÜ Endüstri Mühendisliği Tasarım Projesi. DOE ile RAG faktör analizi, sorgu yönlendirme LP modeli, ε-kısıt Pareto analizi, YTÜ vaka çalışması (bkz. Spec 06).

## 2. Değişmez ilkeler (öncelik sırasıyla)

| # | İlke | Pratikte anlamı |
|---|---|---|
| P1 | **Güvenlik ve gizlilik pazarlık konusu değildir** | Bir özellik güvenlik gereksinimini zayıflatıyorsa özellik bekler. "Taş gibi güvenlik" kullanıcının açık talebidir. |
| P2 | **Güven ürünün kendisidir: uydurma yok** | Kaynaksız cevap verilmez. Emin olunmayan yerde dürüst "bilmiyorum" + yönlendirme. Yanlış cevap, cevapsızlıktan pahalıdır. |
| P3 | **Kiracı izolasyonu mutlaktır** | Bir kurumun verisi başka kuruma hiçbir yoldan (arama, önbellek, log, hata) sızmaz. Veritabanı seviyesinde zorlanır (RLS). |
| P4 | **Ölç, tahmin etme** | Performans, kalite ve maliyet iddiaları ölçümle desteklenir: CONFIRMED / REFUTED / OPEN. |
| P5 | **Maliyet bilinci** | Her LLM çağrısı bütçeden düşer. Önbellek, eşik altı ret, kota ve yönlendirme ile gereksiz çağrı yapılmaz. |
| P6 | **Sade ve sürdürülebilir mimari** | Az bileşen, net sınırlar, taşınabilir (docker compose). Sağlayıcıya kilitlenme yok. |
| P7 | **Erişilebilirlik ve kapsayıcılık** | Widget WCAG 2.1 AA; Türkçe karakter yazmayan kullanıcı da doğru cevabı bulur. |

## 3. Kapsam

### 3.1 Kapsamda (v1 — kararlaştırılan ürünün tamamı)

- Çok kiracılı kurum hesapları; davetle/onayla katılım; `.edu.tr` doğrulaması; zorunlu TOTP 2FA; Owner/Editor/Viewer rolleri.
- Bot başına bilgi kaynakları: belge yükleme (PDF, DOCX, TXT, MD, HTML), yönetici serbest metin notları, kurum web sitesinin otomatik taranması (alan adı doğrulamalı), `sources:write` API ile anlık gönderim.
- Ortak mevzuat katmanı (YÖK, KYK, KVKK vb.) — bot başına aç/kapat.
- Hibrit arama (vektör + Türkçe köklü tam metin + yazım hatası toleransı + reranker), madde bazlı chunking, zorunlu kaynak gösterimi, "bilmiyorum", semantik önbellek, SSE akış.
- Çoklu bot: tek widget'ta bot kartları + otomatik yönlendirme (karma model).
- Türkçe + İngilizce (arayüz ve cevap).
- Teslim kanalları: yüzen web widget'ı (iframe + yükleyici script), barındırılan sohbet sayfası (link/QR), mobil WebView, REST API (`pk_` / `sk_` anahtarları).
- 5 katmanlı LLM savunması, PII maskeleme, son kullanıcı soru hakkı limiti, kurum/bot token bütçeleri.
- Yönetim paneli: bot/kaynak yönetimi, test konsolu, yayın kapısı, analitik, bilgi boşlukları, çelişki uyarıları, anahtarlar, üyeler, denetim kaydı.
- Değerlendirme altyapısı: golden set, saldırı seti, yayın kapısı, yük testi, DOE + LP + Pareto.

### 3.2 Kapsam dışı (v1)

- Kişisel/proaktif bildirimler (ör. "notun açıklandı").
- Kimlik doğrulamalı kişisel bilgi sorguları (öğrencinin kendi notu, borcu) — botlar **genel/kamusal bilgi** botudur.
- Üniversite dışı kurumlar.
- Native mobil SDK (v1 mobil = WebView); SSO (v2); `analytics:read` kapsamı (v2); çok botlu birleşik cevap (v2); JavaScript ile render edilen sitelerin taranması (v2); ürün içinde üst kademe LLM (yalnızca final deneyinde senaryo).

## 4. Sözlük

| Terim | Anlam |
|---|---|
| Kurum (institution) | Platformdaki kiracı. Tüm veri bir kuruma aittir. |
| Bot | Kendi kaynakları, adı, konusu ve ayarları olan cevaplayıcı. |
| Widget | Bir web sitesine yerleştirilen, 1..n bot içeren sohbet bileşeni. Kullanım limiti widget başınadır. |
| Kaynak (source) | Bota bilgi sağlayan birim: dosya, not, tarama bölümü, ortak mevzuat koleksiyonu. |
| Belge / sürüm | Bir kaynağın içeriği; her değişiklik yeni sürüm. |
| Chunk (parça) | Aramanın birimi; mevzuatta tipik olarak bir madde. |
| Kaynak kademesi (tier) | Çelişkide öncelik: 1 kurum notu · 2 yüklenen belge · 3 taranan sayfa · 4 ortak mevzuat. |
| Golden set | Beklenen anahtar bilgileri ve kaynakları etiketli soru seti. |
| Yayın kapısı | Bir bot yayına girmeden önce koşulan otomatik kalite + güvenlik testi. |
| Pipeline (j) | Bir sorunun işlenme yolu (önbellek, hafif RAG, tam RAG…). Bkz. Spec 03 §9. |
| Soru türü (i) | Yönlendirme modelinin sınıfları (basit bilgi, usul, yorum…). |
| `pk_` / `sk_` | Açık (tarayıcı, tek bot sohbet) / gizli (sunucudan sunucuya, kapsamlı) anahtar. |
| Canlı test (`live`) | Gerçek LLM'e istek atan ve para harcayan test. |

## 5. Karar kaynağı

Bu spec'lerdeki kararlar 2026-12-06 oturumunda kullanıcı tarafından tek tek onaylandı. Kullanıcının Claude'a bıraktığı konular (retrieval/sohbet mantığı, loglama/gözlemleme, UX, operasyon) spec'lerde **[D]** işaretiyle belirtilmiştir; spec onayı bu kararların da onayıdır.

**Açık kalan kararlar** (spec'leri engellemez; ilgili yerde `AÇIK` etiketiyle duruyor):

| Kod | Konu | Nerede |
|---|---|---|
| OPEN-1 | Sunucu yeri / sağlayıcı, managed vs. kendi DB, aylık bütçe tavanı | Spec 07 §2 |
| OPEN-2 | Son kullanıcı soru hakkı rakamları (ör. 10 soru / N saat) | Spec 04 §8 |
| OPEN-3 | Ürün adı (justbot geçici) | — |
| OPEN-4 | Gemini API anahtarı ve proje hesabı | Spec 07 §6 |

## 6. Gereksinim yazım kuralları (tüm spec'ler için)

- Her gereksinimin kalıcı bir kimliği vardır: `CON-`, `ARC-`, `ING-`, `RAG-`, `SEC-`, `API-`, `EVL-`, `OPS-` + üç hane. Kimlik silinmez; kaldırılan gereksinim `KALDIRILDI` olarak işaretlenir.
- **MUST** = zorunlu, ihlali merge'i bloklar. **SHOULD** = varsayılan; sapma PR'da gerekçelendirilir. **MAY** = isteğe bağlı.
- Her MUST gereksinimin bir **Kabul** kriteri vardır ve bu kriter bir teste (otomatik ya da `live`) dönüşür. Test adı/dosyası gereksinim kimliğini yorumda taşır (`# covers: SEC-014`).
- `[D]` = Claude'a devredilmiş karar. `AÇIK` = henüz karar verilmedi.

## 7. Süreç anayasası (sinefil çerçevesinden uyarlandı)

Bu bölüm repodaki `CLAUDE.md` ve `.claude/rules/*.md` dosyalarının kaynağıdır. "Bu proje vibecoding değildir": kurallar üç katmanda zorlanır.

### 7.1 Zorlama katmanları

- **CON-001 (MUST)** `scripts/check_rules.py` kural kapısı üç katmanda koşar: (1) Claude Code kancası (her Edit/Write sonrası dosya + SessionStart'ta `--all`), (2) pre-commit (staged dosyalar + dal adı; pre-push'ta `scripts/verify_local.py` ile dokunulan alanın test suite'i), (3) GitHub Actions CI. **Kabul:** kasıtlı ihlal içeren bir fixture dosyası üç katmanda da kırmızı verir (`tests/test_check_rules.py`).
- **CON-002 (MUST)** `--no-verify`, `--no-gpg-sign` ve testi susturarak yeşile boyamak yasaktır. CI aynı kontrolleri tekrar koşar.
- **CON-003 (MUST)** Kapı kırmızıyken iş yapılmaz; önce kapı düzeltilir.

### 7.2 Git ve PR

- **CON-010 (MUST)** `main`'e doğrudan commit yok. Dal adı `<tip>/<slug>` (`feat|fix|chore|refactor|docs|test|spec`, 2–5 kelime). Yalnızca merge commit.
- **CON-011 (MUST)** Her iş bir issue'ya bağlıdır (repo GitHub'a bağlanana kadar `docs/issues/` altında yerel kayıt). PR gövdesi şablonu: `## Why` · `## Değişiklik` · `## Risk` · `## Test` · `## Code review` · `## Property test` (girdi alan koda dokunuyorsa) · `## Security` (dokunulan güvenlik sınıfı başına bir satır) · `## Live test` (aşağıda §7.5) · `## DoD`.
- **CON-012 (MUST)** Her PR'da kod incelemesi (`/code-review`) yapılır ve sonucu `## Code review` bölümüne seviye + bulgu sayısıyla yazılır; PR review gate CI'da zorlar. İkinci geliştirici müsaitse ayrıca insan incelemesi yapar.
- **CON-013 (MUST)** CI yeşil + çakışmasız olmadan merge yok. `main` kırmızıysa yeni merge durur.

### 7.3 Kod kuralları

- **CON-020 (MUST)** Uygulama kodu tamamen **İngilizce**: tanımlayıcı, dosya adı, yorum, docstring, log, metrik, test adı, API yolu, commit, dal adı. Türkçe yalnızca: kullanıcıya görünen metin (i18n dosyaları, TR+EN), `docs/`, `CHANGES.md`, `.claude/rules/`. Kapı yeni Türkçe yorumu/logu bloklar.
- **CON-021 (MUST)** Log biçimi `event_name key=value` (yapılandırılmış JSON çıktıda alan olarak). Uygulama kodunda `print()` yok.
- **CON-022 (MUST)** Backend tamamen async: SQLAlchemy 2 async + asyncpg. Yasaklar (kapı zorlar): `import requests`, `httpx.Client(`, async dosyada `time.sleep(`, app kodunda `asyncio.run(`/yeni event loop, senkron `create_engine`/`sessionmaker`/`orm.Session`, `db.query(`, `services/http.py` dışında `httpx.AsyncClient(` kurmak. CPU-yoğun iş `asyncio.to_thread` ya da worker'da.
- **CON-023 (MUST)** Şemanın tek kaynağı Alembic; app kodunda `create_all()` yok. Migration'lar idempotent, `downgrade()` zorunlu, yayımlanmış migration değişmez, zincir tek başlı (kapı tüm ağacı denetler).
- **CON-024 (MUST)** İş mantığı `services/`'te; `routers/` ince kabuk. ORM nesnesi route'tan dönmez, açık Pydantic response modeli kullanılır.
- **CON-025 (MUST)** Bağımlılıklar tam sabitlenir (`==`, lock dosyası; frontend `package-lock.json`). CVE'li sürüm merge'i bloklar.
- **CON-026 (MUST)** Secret kodda, commit'lenmiş env'de, PR metninde, logda yoktur. Değişken listesi `.env.example`.
- **CON-027 (MUST)** Herkese açık (kimliksiz) her uç kodda `# PUBLIC ENDPOINT: <gerekçe>` işaretini taşır ve route tablosu testi (`test_route_auth_table.py`) işaretsiz kimliksiz ucu kırmızı verir.
- **CON-028 (MUST)** Prompt'lar kod gibi sürümlenir: `backend/app/prompts/<ad>.v<N>.md`; çalışan prompt sürümü her sorgu izine (trace) yazılır. Model kimlikleri tam sürümle sabitlenir (takma ad/`latest` yok).
- **CON-029 (SHOULD)** Reuse-first: yeni paylaşılan parça eklemeden önce mevcut olan aranır; kopya mantık yazılmaz.

### 7.4 Test kuralları

- **CON-030 (MUST)** Davranış değişince test şart. Matris: saf mantık → unit; yeni route → integration (gerçek Postgres, ASGI client); auth/yetki → integration token round-trip; migration → taze + mevcut DB; bugfix → regresyon testi; arayüz mantığı → vitest.
- **CON-031 (MUST)** Kullanıcı girdisi alan her uç ve girdiyi ayrıştıran her yardımcı (parser, chunker, normalizer, maskeleyici, URL doğrulayıcı, sniff) **property-based test** alır (Hypothesis; frontend fast-check). API'nin tamamı OpenAPI şemasından üretilen `test_property_api.py` ile taranır: 500 yok, istisna kaçmıyor.
- **CON-032 (MUST)** Testte gerçek kullanıcı verisi, gerçek anahtar, prod snapshot yok. LLM ve embedding varsayılan olarak **sahte (fake) sağlayıcı** ile test edilir (deterministik).
- **CON-033 (MUST)** Push'tan önce dokunulan alanın suite'i yerelde yeşil (`verify_local.py`).

### 7.5 Canlı LLM testleri (kullanıcı kuralı)

- **CON-040 (MUST)** Gerçek LLM/embedding çağıran testler `@pytest.mark.live` ile işaretlenir ve **hiçbir otomasyonda koşmaz** (CI, gece, PR yok).
- **CON-041 (MUST)** Claude, oturum içinde şu durumlarda kullanıcıya **"Canlı testleri koşmak ister misiniz?"** diye sorar: prompt, retrieval, generation, guard veya model konfigürasyonu değiştiğinde; bir bot yayınlanmadan önce; final deneylerden önce. Kullanıcı onaylarsa koşar, sonucu PR'ın `## Live test` bölümüne yazar; onaylamazsa `## Live test: atlandı (kullanıcı kararı)` yazılır.
- **CON-042 (MUST)** Bu kural repodaki `CLAUDE.md`'ye aynen yazılır ki ikinci geliştiricinin oturumları da uygulasın.

### 7.6 Ölçüm, karar ve doküman

- **CON-050 (MUST)** Performans iddiası CONFIRMED (komut + çıktı) / REFUTED / OPEN olarak etiketlenir; `docs/perf/` defterine yazılır.
- **CON-051 (MUST)** Mimari, ürün veya geri dönüşü zor kararlar `docs/kararlar/YYYY-MM-DD-<slug>.md` dosyasına (Bağlam · Karar · Alternatifler · Sonuçlar) yazılır. Spec değişikliği de bir karar kaydıdır.
- **CON-052 (MUST)** Kullanıcıya dönük değişiklik `CHANGES.md` → `## Yayımlanmamış` altına tek satır; yayımlanmış bölüm kilitli.
- **CON-053 (SHOULD)** Doküman ve PR metni kısa: bulgu, kanıt (komut ya da `dosya:satır`), karar.

### 7.7 RAG'e özgü kapılar

- **CON-060 (MUST)** CI'da deterministik kalite regresyonu: sahte LLM ile retrieval metrikleri (recall@k, MRR) dev golden set üzerinde koşar; `main`'e göre 2 puandan fazla düşüş merge'i bloklar (Spec 06 §5).
- **CON-061 (MUST)** CI'da deterministik güvenlik seti: maskeleme, sanitizer, çıktı muhafızı, kiracı izolasyonu, enjeksiyon sezgisel testleri. Herhangi bir düşüş merge'i bloklar.
- **CON-062 (MUST)** Güvenlik yüzeyine dokunan diff (auth, yeni uç, upload/parser, dış istek, sorgu/filtre, prompt/guard, CI/compose/bağımlılık) `security-check` skill'i ile sınıf bazlı denetlenir (Spec 04 §14).

### 7.8 Tamamlanma tanımı (DoD)

Bir iş şu durumda biter: gereksinim kimlikleri PR'da listelenmiş · kabul testleri yazılmış ve yeşil · property test (gerekiyorsa) · güvenlik satırları · kod incelemesi · `CHANGES.md` satırı · gerekiyorsa karar kaydı · canlı test sorusu sorulmuş (gerekiyorsa) · dokümantasyon güncel.

## 8. Ekip ve çalışma düzeni

- 2 geliştirici. Esnek sahiplik: **"Zeka"** (RAG hattı, değerlendirme, DOE/LP) ve **"Ürün"** (ingestion/tarama, panel, widget, kimlik/anahtarlar). Pratikte işin büyük bölümünü proje sahibi Claude ile birlikte yürütür; sahiplik onay değil, bilgi yönlendirmesidir.
- Spec sırası = uygulama sırası değildir; uygulama planı Spec 00 onayından sonra issue'lara bölünür.

## 9. Spec haritası

| # | Dosya | Konu |
|---|---|---|
| 00 | bu dosya | Anayasa, kapsam, süreç |
| 01 | `01-mimari-ve-veri-modeli.md` | Bileşenler, repo düzeni, veri modeli, RLS |
| 02 | `02-bilgi-alma.md` | Yükleme, ayrıştırma, chunking, embedding, tarama, kaynak öncelikleri |
| 03 | `03-rag-hatti.md` | Arama, reranker, üretim, kaynak gösterimi, önbellek, yönlendirme, J seti |
| 04 | `04-guvenlik.md` | Tehdit modeli, LLM savunması, kimlik, anahtarlar, limitler, KVKK |
| 05 | `05-api-widget-panel.md` | API sözleşmesi, SSE, widget, barındırılan sayfa, panel ekranları, UX |
| 06 | `06-degerlendirme.md` | Golden set, metrikler, eşikler, saldırı seti, yayın kapısı, yük testi, DOE/LP |
| 07 | `07-operasyon.md` | Dağıtım, gözlemleme, yedekleme, olay planları, maliyet |
