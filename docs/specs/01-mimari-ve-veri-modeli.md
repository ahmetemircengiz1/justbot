# Spec 01 — Mimari ve Veri Modeli

> Durum: **Taslak v1** · 2026-12-06 · Üst: Spec 00

## 1. Teknoloji seçimleri

| Katman | Seçim | Not |
|---|---|---|
| Dil / çalışma zamanı | Python 3.12 | Tip ipuçları zorunlu, `mypy --strict` hedef (app kodu) |
| Web çatısı | FastAPI (async) + Pydantic v2 | Uvicorn worker'ları |
| ORM / sürücü | SQLAlchemy 2 async + asyncpg | Alembic migration |
| Veritabanı | PostgreSQL 17 + pgvector ≥0.8 + `pg_trgm` + `unaccent` | Türkçe tam metin için yerleşik `turkish` snowball yapılandırması |
| Önbellek / kuyruk / limit | Redis 7 | Dışa yayımlanmaz |
| Arka plan işleri | `taskiq` + `taskiq-redis` (async, Redis tabanlı) **[D]** | arq yalnız bakım modunda; karar: `docs/kararlar/2026-12-07-is-kuyrugu-taskiq.md` |
| LLM | Gemini 3.1 Flash Lite (tam sürüm kimliğiyle sabit) | Sağlayıcı arayüzü arkasında |
| Embedding | Gemini `gemini-embedding-001`, 768 boyut, L2-normalize | Sağlayıcı arayüzü arkasında; chunk başına model kimliği saklanır |
| Reranker | Yerel cross-encoder servisi **[D]**: `BAAI/bge-reranker-v2-m3`, resmî ağırlıklardan imaj derlemesinde ONNX/int8'e dönüştürülür, CPU | Ayrı konteyner (compose profili `rerank`, yalnız iç `rerank` ağı); zaman aşımında reranksız devam (Spec 03 §5). Karar: `docs/kararlar/2026-12-13-reranker.md` |
| Belge ayrıştırma | `pypdfium2` + `pdfplumber` (PDF), `python-docx` (DOCX), `trafilatura` (HTML), Tesseract `tur+eng` (taranmış PDF OCR) **[D]** | **PyMuPDF kullanılmaz (AGPL, ticari ürünle uyumsuz)**. Lisanslar CI'da denetlenir (OPS) |
| Ters vekil | Caddy (otomatik TLS) | Önünde Cloudflare |
| Panel frontend | React + TypeScript + Vite | Backend ile aynı origin'den statik sunulur |
| Widget | Framework'süz TypeScript, esbuild ile tek dosya | Yükleyici < 10 KB gzip hedefi |
| Konteyner | Docker + docker compose | Tek komutla kalkar, sağlayıcıdan bağımsız |
| Gözlemleme | Prometheus + Grafana + Alertmanager, yapılandırılmış JSON log **[D]** | Spec 07 |

- **ARC-001 (MUST)** Dış sağlayıcılar (LLM, embedding, reranker, e-posta, captcha) birer **port** arayüzünün (`LLMProvider`, `EmbeddingProvider`, `Reranker`, `Mailer`, `HumanCheck`) arkasındadır; her birinin deterministik `Fake*` uygulaması vardır. **Kabul:** tüm non-live test suite'i hiçbir ağ çağrısı olmadan geçer (ağ erişimi test sırasında soket seviyesinde engellenir).
- **ARC-002 (MUST)** Hiçbir bileşen bulut sağlayıcısına özel yönetilen servis gerektirmez; tüm sistem `docker compose up` ile tek makinede kalkar.

## 2. Bileşenler

```
                    Cloudflare (DNS, WAF, DDoS, Turnstile)
                              │
                         Caddy (TLS)
             ┌────────────────┼─────────────────────────┐
             ▼                ▼                         ▼
      chat.<alan>/       api.<alan>/v1             panel.<alan>/
   (barındırılan sohbet   (FastAPI: widget,       (React SPA + /admin/api
    sayfası, widget.js)    kurum API'si)            aynı origin, cookie)
             └───────────────┬──────────────────────────┘
                             ▼
                      api (FastAPI, N worker)
             ┌──────────┬────┴─────┬───────────┬─────────────┐
             ▼          ▼          ▼           ▼             ▼
        Postgres     Redis     reranker    worker (taskiq) Gemini API
       (+pgvector)  (cache,   (CPU, iç ağ) ingestion,     (dış; yalnız
                    limit,                 tarama, eval,  egress proxy
                    kuyruk)                bakım işleri   allowlist)
                                               │
                                               ▼
                                        parser-sandbox
                                     (dışa ağsız, salt okunur,
                                      kaynak sınırlı)
```

| Servis | Sorumluluk | Ağ |
|---|---|---|
| `api` | HTTP uçları, sohbet hattı, kimlik, limit | iç ağ + egress (yalnız allowlist) |
| `worker` | Ingestion, embedding toplu iş, tarama, zamanlanmış işler, yayın kapısı, saklama/silme | iç ağ + egress (tarayıcı istisnası, Spec 04 §10) |
| `parser-sandbox` | Dosya ayrıştırma + OCR | **dışa çıkış yok**: yalnız worker'ın bulunduğu iç `sandbox` ağı; yalnız worker'dan iş alır (karar 2026-12-11-parser-sandbox) |
| `reranker` | Cross-encoder skoru | yalnız iç ağ, egress yok |
| `postgres`, `redis` | Durum | yalnız iç ağ, host'a yayımlanmaz |
| `caddy` | TLS, statik dosyalar, başlıklar | dış |
| `prometheus`, `grafana`, `alertmanager` | Gözlemleme | iç ağ; Grafana yalnız VPN/IP allowlist |

- **ARC-010 (MUST)** Ayrıştırma (parse) asla `api` ya da `worker` sürecinde yapılmaz; yalnızca dışa çıkışı olmayan (yalnız worker'a açık iç ağ) `parser-sandbox` konteynerinde, iş başına zaman ve bellek sınırıyla yapılır. **Kabul:** sandbox içinden dış ağa bağlantı denemesi başarısız olur (entegrasyon testi).
- **ARC-011 (MUST)** Uzun süren işler (ingestion, tarama, toplu embedding, yayın kapısı, değerlendirme) istek-yanıt yolunda çalışmaz; kuyruğa alınır, iş durumu `jobs` tablosundan izlenir.

## 3. Repo düzeni

```
justbot/
├── CLAUDE.md · AGENTS.md · CHANGES.md · README.md · VERSION
├── .claude/ (rules/*.md path-scoped, skills/, settings.json kancaları)
├── .github/ (workflows/, pull_request_template.md)
├── backend/
│   ├── app/
│   │   ├── main.py · config.py · db.py · logging_setup.py
│   │   ├── models/          # SQLAlchemy modelleri
│   │   ├── schemas/         # Pydantic istek/yanıt
│   │   ├── routers/         # ince kabuk: widget, chat, institution_api, admin/*
│   │   ├── services/        # iş mantığı
│   │   │   ├── ingestion/   # sniff, parse client, chunking, embedding
│   │   │   ├── crawl/
│   │   │   ├── rag/         # retrieval, rerank, generation, citations, cache, routing
│   │   │   ├── guard/       # input, masking, output guard, sanitizer, canary
│   │   │   ├── auth/ · keys/ · limits/ · audit/
│   │   │   └── http.py      # tek dış HTTP istemcisi
│   │   ├── providers/       # LLM/embedding/reranker portları + fake'ler
│   │   ├── prompts/         # sürümlü prompt dosyaları
│   │   ├── workers/         # taskiq görevleri
│   │   └── i18n/            # backend kullanıcı mesajları TR/EN
│   ├── alembic/
│   └── tests/
├── parser/                  # parser-sandbox servisi (ayrı imaj)
├── reranker/                # reranker servisi (ayrı imaj)
├── panel/                   # React + TS
├── widget/                  # yükleyici + barındırılan sohbet sayfası (TS)
├── eval/                    # golden set, saldırı seti, koşucu, DOE, LP, raporlar
├── loadtest/                # Locust senaryoları
├── deploy/                  # compose dosyaları, Caddyfile, prometheus, grafana
├── scripts/                 # check_rules.py, verify_local.py, security_surface.py …
└── docs/ (specs/, kararlar/, perf/, runbooks/, issues/)
```

## 4. Çok kiracılık ve izolasyon

- **ARC-020 (MUST)** Kiracıya ait her tabloda `institution_id NOT NULL` bulunur ve **PostgreSQL Row-Level Security** açıktır (`ENABLE` + `FORCE ROW LEVEL SECURITY`). Politika: `institution_id = current_setting('app.institution_id')::uuid`.
- **ARC-021 (MUST)** Uygulama veritabanına süper kullanıcı olmayan, `BYPASSRLS` yetkisi olmayan `justbot_app` rolüyle bağlanır. Migration'lar ayrı `justbot_owner` rolüyle koşar. Platform bakım işleri (saklama süresi silmesi vb.) ayrı `justbot_maint` rolüyle ve denetim kaydıyla çalışır.
- **ARC-022 (MUST)** Her istek/iş, oturumda kiracıyı `SET LOCAL app.institution_id = …` ile transaction başında ayarlar (tek bir `tenant_session()` bağımlılığı üzerinden). Kiracı ayarlanmamış bir oturumda kiracı tablosu sorgusu **sıfır satır** döner (politika `current_setting(..., true)` NULL ise eşleşmez).
- **ARC-023 (MUST)** Vektör ve tam metin aramaları ayrıca açık `bot_id`/`institution_id` filtresi taşır (savunma derinliği; RLS'e ek).
- **ARC-024 (MUST)** Ortak mevzuat katmanı, özel **platform kiracısına** (`institution_id = PLATFORM`) aittir. Okuma politikası: kendi kiracın **veya** `PLATFORM` satırları **ve** botun o koleksiyonu açmış olması. Platform satırlarına yalnız `justbot_maint` yazar.
- **Kabul (ARC-020…024):** `test_tenant_isolation.py` — iki kurum, her birinde işaretli "canary" belge; A'nın oturumuyla tüm okuma uçları, arama, önbellek ve dışa aktarma B'nin işaretini **hiçbir zaman** döndürmez; kiracı ayarlanmamış oturum 0 satır görür; `justbot_app` rolüyle `SET row_security = off` başarısızdır.

## 5. Veri modeli

Kimlikler: iç birincil anahtar `uuid` (v7); dışa görünen kimlikler önekli rastgele dizgedir (`bot_…`, `wdg_…`, `src_…`, `doc_…`, `cnv_…`). Ardışık tam sayı kimlik dışa sızmaz. Tüm zaman damgaları `timestamptz` (UTC).

### 5.1 Kurum, kullanıcı, yetki

| Tablo | Ana alanlar |
|---|---|
| `institutions` | id, public_id, name, slug, status (`pending/active/suspended`), allowed_email_domains[], plan, monthly_token_budget, student_number_format (şablon, SEC-030), conversation_retention_days (1–90, varsayılan 90; SEC-132), created_at |
| `users` | id, email (citext, unique), password_hash (Argon2id), email_verified_at, totp_secret_enc, totp_enabled_at, status, failed_login_count, locked_until (giriş kilidi Redis'te tutulur, bu iki sütun yazılmaz: `docs/kararlar/2026-12-07-giris-kilidi-redis.md`) |
| `memberships` | user_id, institution_id, role (`owner/editor/viewer`), created_at — unique(user, institution) |
| `invites` | institution_id, email, role, token_hash, expires_at (72 sa), used_at, invited_by |
| `user_sessions` | id, user_id, refresh_token_hash, family_id, created_at, last_used_at, expires_at, revoked_at, ip_hash, user_agent |
| `recovery_codes` | user_id, code_hash, used_at |
| `platform_staff` | user_id, role (`support/admin`) — kurum üyeliğinden ayrı |
| `support_access_grants` | institution_id, staff_user_id, granted_by, scope, expires_at, reason |

### 5.2 Bot, widget, anahtar

| Tablo | Ana alanlar |
|---|---|
| `bots` | id, public_id, institution_id, name, slug, description, topic_profile, sample_questions[], languages[], status (`draft/published/paused`), content_version (int), published_version, settings (jsonb: top_k, tonlama, birim iletişim bilgisi, duyuru süresi gün, paylaşımlı koleksiyonlar[]), profile_embedding vector(768) |
| `widgets` | id, public_id, institution_id, name, allowed_origins[], theme (jsonb), auto_routing (bool), usage_limit (jsonb: soru sayısı, pencere saat), status |
| `widget_bots` | widget_id, bot_id, position |
| `publishable_keys` | id, institution_id, widget_id, prefix, key_hash, created_at, revoked_at |
| `api_keys` | id, public_id (`key_`), institution_id, name, key_prefix, key_hash, previous_key_hash + previous_valid_until (yenileme, ≤ 24 saat), scopes[], bot_ids[] (boş = tüm botlar), ip_allowlist cidr[], rate_limit_per_min, expires_at, last_used_at, revoked_at, created_by |

### 5.3 Kaynak ve içerik

| Tablo | Ana alanlar |
|---|---|
| `sources` | id, public_id, institution_id, bot_id (NULL = platform koleksiyonu, yalnız platform kiracısında), kind (`file/note/crawl_section/push`), tier (1–4), title, status (`pending/active/disabled`), external_id (bot başına tekil, ING-100), approved_at, created_by |
| `documents` | id, public_id, source_id, bot_id (kaynağınki), institution_id, external_url, title, original_filename (yalnız görüntü, SEC-070), content_type, language, published_at (duyuru tarihi), is_announcement, pinned, expires_at, current_version_id (yalnız kendi sürümü; sha256 sürümde) |
| `document_versions` | id, institution_id, document_id, bot_id (belgeninki), version_no, storage_key, sha256, byte_size, parsed_at, parser_version, page_count, quality (jsonb, ING-025), status (`pending/ready/failed`), error_code |
| `chunks` | id, institution_id, bot_id, document_version_id, ordinal, heading_path (text[]), context_header (ING-036), article_no, page_from/page_to, text, text_folded, token_count, content_sha (ING-053), tsv (üretilmiş: `turkish`, bağlam başlığı + metin), tsv_folded (üretilmiş: `simple`, katlanmış bağlam başlığı + metin), embedding vector(768), embedding_model, tier, published_at, expires_at, pinned, is_active, flags[], review_status (`none/pending/approved/rejected`; ING-041: inceleme bitmeden `is_active` olamaz), attrs (jsonb, ör. `ocr`) |
| `bot_vocabulary` | institution_id, bot_id, term_folded, frequency (terimi taşıyan aranabilir chunk sayısı) — yazım düzeltme sözlüğü (trigram indeksli); `content_version` ile aynı işlemde yeniden kurulur |
| `collections` | id, public_id (`col_`), key, name, description, official_url (https), effective_date, source_id (platform kiracısının kaynağı), status (`active/retired`); kiracı tablosu değil, yalnız `justbot_maint` yazar (karar: `docs/kararlar/2026-12-20-ortak-mevzuat-koleksiyonlari.md`) |
| `bot_collections` | institution_id, bot_id, collection_id, enabled_at, enabled_by; kiracı tablosu (RLS). `chunks.collection_id` platform parçasını koleksiyona bağlar; kiracı yalnız botlarından birinin açtığı koleksiyonun satırlarını okur (ARC-024) |
| `conflicts` | id, public_id (`cfl_`), institution_id, bot_id, chunk_a < chunk_b, kind (`date/amount/percent/duration/count`), topic, value_a, value_b, detected_at, status (`open/resolved/dismissed`), resolved_at, resolved_by (karar: `docs/kararlar/2026-12-20-celiski-tespiti.md`) |
| `crawl_targets` | id, institution_id, bot_id, domain_id, start_urls[], include_patterns[], exclude_patterns[], is_announcement_section, schedule, max_pages |
| `crawl_pages` | id, target_id, url, etag, last_modified, content_hash, last_status, consecutive_failures, last_crawled_at, document_id |
| `domains` | id, public_id (`dom_`), institution_id, hostname (kurumda tekil), verification_method (`dns_txt/meta`), token (gizli değil; kurum yayınlar), verified_at (düşünce boşalır), last_checked_at, next_check_at, last_error (`not_found/unreachable`), failures |
| `crawl_targets` | id, public_id (`crw_`), institution_id, bot_id, domain_id, source_id (`crawl_section`, tekil), name, start_urls[] (1–10), include_patterns[], exclude_patterns[] (≤ 50, yol kalıbı, `*`), is_announcement, max_pages (≤ 500), enabled, next_run_at, last_run_at, last_job_id, last_summary (jsonb: sayılar + ilk 50 değişiklik); okuduğu yer değişmez (yalnız ad, hariç tutma ekleme, enabled) |
| `crawl_pages` | id, institution_id, target_id, url (hedefte tekil), etag, last_modified, content_hash (aramadaysa dolu), last_status, consecutive_failures, last_crawled_at, document_id (belge silinince boşalır) |

İçerik tablolarında üst kayda bağlantı bileşik yabancı anahtarla (`(parent_id, institution_id)` → üstün `UNIQUE (id, institution_id)`) kurulur: FK denetimi RLS'den geçmediği için, bir kurumun satırı başka kurumun botuna/belgesine bağlanamaz. `bot_id` kaynak → belge → sürüm boyunca taşınır ve chunk/iş `(sürüm, kurum, bot)` ile bağlanır: chunk yalnız kendi botunun belgesine ait olabilir. Destek oturumu `metadata` kapsamıyla açıldığında `app.support_scope` ayarlanır ve `document_versions`, `chunks` politikaları (`app_content_readable()`) içeriği gizler; kapsam yazılmamışsa içeriği yalnız üye ya da kullanıcısız (worker) oturum okur (karar kaydı 2026-12-10-icerik-veri-modeli).

İndeksler: `chunks.embedding` HNSW (`vector_cosine_ops`, m=16, ef_construction=64 — DOE/perf ile ayarlanır); `tsv`, `tsv_folded` GIN; `bot_vocabulary.term_folded` GIN `gin_trgm_ops`; `(bot_id, is_active)` kısmi indeksler.

### 5.4 Sohbet, iz, geri bildirim

| Tablo | Ana alanlar |
|---|---|
| `conversations` | id, public_id, institution_id, widget_id (FK widget tablosuyla, M6), bot_id, channel (`widget/hosted/api`), anon_subject_hash, language, started_at, last_activity_at (30 dk hareketsizlik, RAG-020), expires_at (90 gün) |
| `messages` | id, public_id, conversation_id, institution_id, role (`user/assistant`), text_masked (≤ 8000), citations (jsonb dizi), refusal_reason (yalnız asistan: `low_relevance/model_no_answer/grounding_failed/out_of_scope/input_guard/output_guard/search_only`), created_at |
| `query_traces` | id, message_id, institution_id, bot_id, pipeline_j, query_class_i, router_confidence, cache_hit, retrieved (jsonb: chunk id + skorlar), rerank_scores, prompt_version, model_id, tokens_in/out, cost_micro_usd, timings_ms (jsonb: her aşama), flags[] (ör. `rerank_skipped`), guard_flags[], ttft_ms, total_ms |
| `feedback` | message_id, institution_id, rating (`up/down`), reason_code, comment_masked |
| `knowledge_gaps` | id, public_id, institution_id, bot_id, embedding_model, status (`open`/`resolved`), resolved_document_id, resolved_by, resolved_at — cevapsız kalan soruların kümesi; soru metni kopyalanmaz |
| `knowledge_gap_members` | answer_message_id, question_message_id, gap_id, institution_id, bot_id, embedding (sorunun kendi embedding'i), created_at — kümenin üyeleri; mesajlarla birlikte silinir (cascade). Kümesiz (`gap_id` boş) üye, kümelenemeyen bir cevabın "bakıldı" işaretidir: önünde soru yok, soru boş ya da sağlayıcı reddediyor. Sayı ve son görülme üyelerden hesaplanır (karar: `docs/kararlar/2026-12-18-bilgi-bosluklari.md`) |
| `usage_daily` | institution_id, bot_id, day, questions, tokens_in, tokens_out, cost_micro_usd, cache_hits, refusals |
| `jobs` | id, public_id, institution_id, bot_id, document_version_id, kind (`ingest/reembed/delete`), state (Spec 02 §12), error_code (Spec 02 §12; `failed` ⇔ sert hata kodu, `injection_flagged` yalnız uyarı), progress, attempts, locked_until, created_by, created_at, updated_at, finished_at |
| `audit_log` | id, institution_id, actor (user/staff/system/api_key), action, target, metadata (jsonb, PII'siz), ip_hash, created_at, prev_hash, row_hash |

- **ARC-030 (MUST)** `audit_log` yalnızca eklemeye açıktır: `justbot_app` rolünün UPDATE/DELETE yetkisi yoktur; her satır önceki satırın özetini taşır (hash zinciri). **Kabul:** UPDATE denemesi yetki hatası verir; zincir doğrulama script'i bozulmuş satırı bulur.
- **ARC-031 (MUST)** `messages`, `feedback`, `knowledge_gaps`, `query_traces` içinde **maskelenmemiş** kullanıcı metni saklanmaz (Spec 04 §6).
- **ARC-032 (MUST)** İçerik değişikliği (yeni/silinen/değişen chunk, açılan/kapanan paylaşımlı koleksiyon) bot `content_version`'ını artırır; önbellek anahtarları bu sürümü içerir (Spec 03 §8).

## 6. Yapılandırma

- **ARC-040 (MUST)** Tüm ayarlar `config.py`'de tipli (`pydantic-settings`), ortam değişkeninden okunur; `.env.example` kanonik listedir.
- **ARC-041 (MUST)** Üretimde zayıf/varsayılan secret ile başlatma reddedilir (uzunluk/entropi kontrolü, `changeme` vb. kara liste). **Kabul:** zayıf `SESSION_SECRET` ile `create_app()` hata fırlatır.
- **ARC-042 (MUST)** Bot bazlı ayarlar (top_k, eşikler, duyuru süresi) DB'de; platform varsayılanları `config.py`'de; eşikler kodda sabit değil, değerlendirmeyle kalibre edilir ve karar kaydıyla değiştirilir.

## 7. İstek akışları (özet)

**Widget sohbeti:** widget.js → `POST /v1/widget/sessions` (pk_, Origin, Turnstile) → kısa ömürlü oturum token'ı → `POST /v1/chat` (SSE) → limit kontrolü → giriş muhafızı + maskeleme → yönlendirme (bot seçimi) → soru türü sınıflama + pipeline seçimi → önbellek → hibrit arama → rerank → üretim (akış) → çıktı muhafızı (akış sırasında) → kaynak doğrulama → `done` olayı → iz yazımı (async).

**Belge yükleme:** panel → `POST /admin/api/bots/{id}/sources/files` (akışla, auth sonrası) → bayt sniff + boyut sınırı → nesne depolama → iş kuyruğu → parser-sandbox → chunking → enjeksiyon taraması → embedding (toplu) → `chunks` → çelişki tespiti → içerik sürümü artışı → (yayınlıysa) değişiklik özeti.

Ayrıntılar: Spec 02, 03, 05.

## 8. Ölçeklenme yolu (bilgi amaçlı)

1. Tek makine (tüm servisler). 2. Postgres ayrı makineye + PgBouncer (transaction pooling; asyncpg `statement_cache_size=0`). 3. `api` yatay çoğaltma (durumsuz; oturum Redis'te). 4. Reranker ayrı makine / GPU. 5. Okuma replikası (analitik). Her adım ölçümle tetiklenir (P4).
