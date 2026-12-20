# Spec 05 — API, Widget, Barındırılan Sayfa ve Panel

> Durum: **Taslak v1** · 2026-12-06 · Üst: Spec 00, 03, 04
> UX kararları **[D]**.

## 1. Üç kapı (kullanıcı onaylı)

| Kapı | Kimlik | Kim | Yol öneki |
|---|---|---|---|
| Sohbet kapısı | `pk_` → kısa ömürlü oturum token'ı | Tarayıcı (widget / barındırılan sayfa / WebView) | `/v1/widget/*`, `/v1/chat/*` |
| Kurum API'si | `sk_` (`Authorization: Bearer`) | Kurumun sunucusu | `/v1/bots/*`, `/v1/jobs/*` |
| Yönetim paneli | Oturum çerezi + 2FA | Kurum yöneticileri | `/admin/api/*` (panel ile aynı origin) |

Platform yönetimi (personel) ayrı önek `/platform/api/*`, ayrı rol, IP allowlist.

**Platform kapısı ve davetler** (karar: `docs/kararlar/2026-12-07-platform-kapisi-ve-davetler.md`). Allowlist dışı, personel olmayan ya da MFA'sı eksik çağrıya `/platform/api` her durumda 404 döner.

| Uç | Kimlik | Amaç |
|---|---|---|
| `GET /platform/api/institutions` | personel | Kurum listesi (imleçle sayfalı) |
| `POST /platform/api/institutions` | personel `admin` + son 10 dk TOTP | Kurum oluştur (`pending`) |
| `POST /platform/api/institutions/{id}/activate`, `…/suspend` | `admin` + TOTP | Onay, askıya alma |
| `PUT /platform/api/institutions/{id}/domains` | `admin` + TOTP | İzinli e-posta alan adları |
| `POST /platform/api/institutions/{id}/owner-invites` | `admin` + TOTP | İlk Owner daveti (kurumda Owner varsa 409) |
| `POST /admin/api/invites/preview` | davet tokeni | Kurum adı, rol, hesap var mı |
| `POST /admin/api/invites/accept` | davet tokeni | Yeni hesap: parola, hesap, üyelik, MFA'sı tamamlanmamış oturum |
| `POST /admin/api/invites/join` | `AdminSession` (e-posta davetle aynı) | Var olan hesabın katılması |

**Kurum kapsamlı panel uçları** (karar: `docs/kararlar/2026-12-07-roller-ve-aktif-kurum.md`). Aktif kurum yolda taşınıyor; rol her istekte DB'deki üyelikten okunuyor. Üye olmayan ya da yabancı kimlik → 404; askıdaki kurum ya da yetersiz rol → 403.

| Uç | Rol | Amaç |
|---|---|---|
| `GET /admin/api/institutions` | oturum | Kullanıcının kurumları ve rolleri |
| `GET /admin/api/institutions/{id}/members` | Owner | Üye listesi |
| `POST …/{id}/members/{usr}/role` | Owner + son 10 dk TOTP | Rol değiştirme; son Owner → 409 `last_owner` |
| `POST …/{id}/members/{usr}/remove` | Owner + TOTP; gövdede `confirm_email` (API-061) | Üye çıkarma; son Owner → 409 `last_owner` |
| `GET/POST …/{id}/invites` | Owner (Owner rolüyle davet + TOTP) | Açık davetler, davet gönderme |
| `POST …/{id}/invites/{inv}/revoke` | Owner | Açık daveti iptal |
| `GET …/{id}/settings` | Owner | Kurum ayarları: öğrenci numarası deseni, konuşma saklama süresi (gün) ve üst sınırı |
| `PATCH …/{id}/settings` | Owner + son 10 dk TOTP | Yalnız gönderilen alan değişir; desen `null`/boş ise silinir; saklama süresi 1–90 gün. Süre kısalınca mevcut konuşmaların silinme zamanı da öne çekilir, uzayınca hiçbiri uzamaz; değişiklik denetim kaydına desenin kendisi olmadan yazılır (karar: `docs/kararlar/2026-12-18-kurum-ayarlari.md`) |
| `GET …/{id}/knowledge-gaps` | Editor+ | Cevaplanamayan soru kümeleri (RAG-141): `status=open\|resolved`, isteğe bağlı `bot_id`; açıklar en çok sorulandan, kapatılanlar en yeniden; en çok 100. Her kümede sayı, ilk/son görülme ve son sorulan üç soru (maskeli, okurken yeniden maskelenir); süresi dolan konuşmanın sorusu görünmez |
| `POST …/{id}/knowledge-gaps/{gap}/resolve` | Editor+ | `{title, body_markdown}`: kümenin botuna kurum notu yazılır (not ucunun bütün denetimleri), küme `resolved` olur; denetim kaydı `knowledge_gap.resolved`. Kapalı kümede 409 `gap_resolved` (karar: `docs/kararlar/2026-12-18-bilgi-bosluklari.md`) |
| `GET …/{id}/support-grants` | Owner | Destek erişim izinleri (etkin ve geçmiş) |
| `POST …/{id}/support-grants` | Owner + son 10 dk TOTP | Personel e-postası, kapsam (`metadata`/`content`), 1–72 sa, gerekçe (SEC-050) |
| `POST …/{id}/support-grants/{sag}/revoke` | Owner | İzni iptal; bir sonraki istekte geçersiz |
| `GET …/{id}/audit` | Owner | Denetim kaydı; filtre `action` (ad ya da kategori), `actor`, `since`/`until`; imleçli (karar: `docs/kararlar/2026-12-08-denetim-kaydi-ekrani.md`) |
| `GET …/{id}/bots`, `GET …/{id}/bots/{bot}` | her üye | Bot listesi (imleçli) ve ayrıntısı |
| `POST …/{id}/bots` | Owner, Editor | Bot oluştur (taslak); `slug` verilmezse addan türetilir ve çakışırsa numaralanır; seçilen slug çakışırsa 409 `slug_taken`; kurum başına 50 bot, aşımda 409 `bot_limit_reached` (karar: `docs/kararlar/2026-12-10-bot-yonetimi.md`) |
| `PATCH …/{id}/bots/{bot}` | Owner, Editor | Ad, slug, açıklama, konu profili, örnek sorular, diller, ayarlar (`announcement_ttl_days`, `contact_info`, `top_k` 4–10; `null` platform varsayılanına döner) |
| `POST …/{id}/bots/{bot}/publish`, `POST …/{id}/bots/{bot}/pause`, `GET …/{id}/bots/{bot}/status-changes` | yayınlama: Owner + son 10 dk TOTP; duraklatma: Owner; geçmiş: her üye | Yayınlama yayın kapısından geçer (Spec 06 §7): botun **güncel içerik sürümünün** son 24 saatte biten bir koşusu gerekir; yoksa 409 `gate_required`. Geçtiyse yayınlanır (gerekçe isteğe bağlı); saldırılar dışında kaldıysa 409 `gate_failed`, Owner incelediği koşuyu adıyla vererek `{"override_run_id": "gate_…", "reason": "…"}` (10–500 karakter) yine de yayınlayabilir; bu arada başka bir sonuç geçerli olduysa 409 `gate_changed`; saldırılarda kaldıysa 409 `gate_security_failed`, geçersiz kılınamaz ve içerik değişene dek sonraki koşular da kaldırmaz (EVL-052). Duraklatma (yayında → duraklatıldı) gerekçe ister; başka geçiş 409 `invalid_transition`. `bot_status_changes` koşuyu (`gate_run_id`) ve geçersiz kılmayı tutar; geçmiş en yeni 20 kayıt, her biri `gate: passed|overridden|null` ile; denetim kaydında `{"gate": "passed"|"overridden"}` (kararlar: `2026-12-17-elle-yayin.md`, `2026-12-19-yayin-kapisi.md`) |
| `GET …/{id}/bots/{bot}/gate/estimate`, `POST …/{id}/bots/{bot}/gate`, `GET …/{id}/bots/{bot}/gate`, `GET …/{id}/bots/{bot}/gate/{run}` | Editor+ | Yayın kapısı: koşu öncesi token tahmini ve (fiyat ayarlıysa) maliyet (EVL-053); koşu başlatma 202 (aynı içerik ve kapı sürümünün son 24 saatte geçen, saldırılarda kalan ya da hâlâ süren koşusu varsa o döner; saldırılar dışında kalan bir sonuç yeniden ölçülebilir; bot başına 24 saatte en çok 5 koşu, sonra 429 `rate_limited`; iş `gate` türünde kuyruğa girer, kurumun aylık bütçesinden düşer); en son koşu ya da `{"run": null}`; koşu sonucu: durum `queued·running·passed·failed·overridable·error` (+ `error_code`: `insufficient_content·budget_exhausted·provider_failed`), bölümler ve maskeli madde madde sonuç (EVL-052) |
| `POST …/{id}/bots/{bot}/delete` | Owner + son 10 dk TOTP; gövdede `confirm_name` (API-061) | Bot silme; kaynakları, belgeleri, chunk'ları, işleri ve depodaki dosyalarıyla |
| `POST …/{id}/bots/{bot}/sources/files` | Owner, Editor | Dosya yükleme: ham gövde akışla (rol ve kota kontrolünden sonra okunur), ad `X-Filename` başlığında (yüzde kodlu); tür baytlardan (PDF, DOCX, TXT, MD, HTML); 25 MB/dosya → 413, kurum kotası → 409 `storage_quota_exceeded`, aynı dosya → 409 `duplicate_document`, tür → 415, arşiv bombası/boş → 422; T.C. kimlik no/IBAN deseninde `warnings` (karar: `docs/kararlar/2026-12-10-yukleme-ve-notlar.md`) |
| `POST …/{id}/bots/{bot}/sources/notes` | Owner, Editor | Kurum notu (kademe 1): `title`, `body_markdown` (≤ 20.000 karakter; ham HTML, görsel ve http(s)/mailto/tel dışı bağlantı yok), `pinned` |
| `POST …/{id}/bots/{bot}/sources/{src}/approve` | Owner, Editor | API ile itilen ilk kaynağı yayına al (ING-101): indekslenmiş parçaları hemen, sonraki sürümleri kendiliğinden aranır; işaretli parçalar yine inceleme bekler. Tekrarı bir şey değiştirmez |
| `GET …/{id}/api-keys` | Owner | Gizli anahtarlar (imleçli): ad, önek, kapsamlar, botlar, izinli adresler, sınır, son kullanım, bitiş. Düz anahtar dönmez |
| `POST …/{id}/api-keys` | Owner + son 10 dk TOTP | `{name, scopes, bot_ids?, ip_allowlist?, expires_in_days? (365, en çok 730), rate_limit_per_min?}`; düz `sk_` anahtarı **bir kez** döner. En çok 20 etkin anahtar |
| `POST …/{id}/api-keys/{key}/rotate` | Owner + son 10 dk TOTP | Yeni anahtar; eskisi `overlap_hours` (0–24) daha çalışır |
| `POST …/{id}/api-keys/{key}/revoke` | Owner | İptal, bir sonraki istekten itibaren geçerli. TOTP istemez: sızan anahtar hemen durdurulabilsin |
| `GET/POST …/{id}/domains`, `DELETE …/domains/{dom}` | Owner | Alan adları (en çok 20) ve yayınlanacak kayıt (TXT değeri ya da meta etiketi) |
| `POST …/{id}/domains/{dom}/check` | Owner | Denetimi ister (202), isteğe bağlı `{method}`; bakan worker'dır, sonuç listeden okunur |
| `GET …/{id}/bots/{bot}/documents`, `GET …/{id}/bots/{bot}/documents/{doc}` | her üye | Belge listesi (imleçli) ve ayrıntısı: kaynak durumu, geçerli ve en son sürüm, sürümler, aranabilir ve incelemede bekleyen parça sayısı, kalite raporu (ING-025: sayfa/OCR/tablo sayıları, uyarılar çağıranın dilinde, yeniden yapılandırma önerisi, kişisel veri uyarısı), başarısız sürümde hata kodu |
| `POST …/{id}/bots/{bot}/documents/{doc}/versions` | Owner, Editor | Yeni sürüm yükleme (dosya yüklemeyle aynı kurallar). Tür belgeninkiyle aynı olmalı, notlar dosyayla güncellenemez → 409 `version_type_mismatch`. Yeni sürüm, işi indekslenince geçerli olur; o zamana dek eski sürüm aranır |
| `GET/POST …/{id}/bots/{bot}/crawl-targets`, `PATCH/DELETE …/crawl-targets/{target}`, `POST …/crawl-targets/{target}/run` | okuma herkes; diğerleri Owner, Editor | Tarama hedefleri (ING-081, ING-090, ING-094): oluşturunca ilk tarama başlar, bulunan içerik hedefin kaynağı onaylanınca (`…/sources/{source}/approve`) aramaya girer. Değişebilen: ad, hariç tutma (yalnız ekleme), açık/kapalı. Silme hedefi ve getirdiği her şeyi kaldırır. Son taramanın özeti: eklenen, değişen, kaldırılan, hata, robots yasağı, JS kabuğu (karar: `docs/kararlar/2026-12-20-tarayici.md`) |
| `GET …/{id}/bots/{bot}/collections`, `PUT …/collections/{collection}` | okuma herkes; açma/kapatma Owner, Editor | Ortak mevzuat koleksiyonları (ING-110, ING-111): platformun etkin koleksiyonları, resmî kaynak bağlantısı, yürürlük tarihi, bot açtıysa belge sayısı ve `enabled`. `{"enabled": bool}` botun içerik sürümünü artırır, denetim kaydına yazılır; aynı durumu yeniden istemek bir şey değiştirmez (204) |
| `GET …/{id}/bots/{bot}/conflicts`, `POST …/conflicts/{conflict}` | okuma herkes; karar Owner, Editor | Çelişki uyarıları (ING-061): iki kaynak yan yana (belge, tarih, değer, alıntı), `status` = `open/resolved/dismissed`, imleçli; karar `{"status": …}`, geri açılabilir, denetim kaydına yazılır. Yalnız iki parçası da aramadayken listelenir |
| `POST …/{id}/bots/{bot}/documents/{doc}/delete` | Owner, Editor | Belge silme: satırlar tek işlemde (aramadan hemen çıkar, `content_version` artar), depodaki dosyalar işlemden sonra; silinemeyen dosyayı yetim taraması kaldırır (karar: `docs/kararlar/2026-12-12-belge-silme-ve-depo-temizligi.md`) |
| `GET …/{id}/bots/{bot}/documents/{doc}/original` | her üye | Orijinal belge yalnız ek olarak (`attachment`, `nosniff`, `sandbox` CSP); HTML asla `text/html` dönmez (SEC-072) |
| `GET …/{id}/bots/{bot}/review-queue`, `POST …/{id}/bots/{bot}/review-queue/{document}/versions/{n}/chunks/{ordinal}` | Owner, Editor | İnceleme kuyruğu (ING-041): enjeksiyon taramasının işaretlediği chunk'lar (`status` = `pending`/`approved`/`rejected`, imleçli). Karar `{"decision": "approve"\|"reject"}`; karar sonradan değiştirilebilir, her karar denetim kaydına yazılır. Onaylanan chunk yalnız embed edilmiş, belgenin güncel sürümünde ve süresi dolmamışsa aramaya girer (karar: `docs/kararlar/2026-12-12-icerik-enjeksiyon-taramasi.md`) |
| `POST …/{id}/bots/{bot}/console` | Owner, Editor | Test konsolu: `{"question", "language"?}` sorusu, bot taslakta olsa da widget'ın hattından geçer (giriş muhafızı, maskeleme, cevap muhafızları, kurum ve bot token bütçesi). Cevap, atıflar ve iz özeti döner: hat, sorgu sınıfı, önbellek, prompt/model sürümü, token, aşama süreleri, bayraklar, getirilen parçalar (belge kimliği, başlık, sıra; skorlar). İç kimlik dönmez, hiçbir şey saklanmaz. Üye başına dakikalık sınır `RATE_CONSOLE_PER_MINUTE`; platform, kurum ve bot katmanları widget'la ortak (karar: `docs/kararlar/2026-12-17-test-konsolu.md`) |
| `GET …/{id}/widgets`, `GET …/{id}/widgets/{wdg}` | her üye | Widget listesi (imleçli) ve ayrıntısı: izinli siteler, tema, soru hakkı (platformun üst sınırlarıyla birlikte), aydınlatma bağlantısı, doğrudan erişim, durum, insan doğrulaması modu (salt okunur; platform yöneticisi değiştirir), anahtar öneki, sıralı bot kimlikleri. Düz anahtar dönmez (karar: `docs/kararlar/2026-12-14-widget-veri-modeli.md`) |
| `POST …/{id}/widgets`, `PATCH …/{id}/widgets/{wdg}` | Owner, Editor | Widget oluştur / düzenle. Oluşturma cevabı düz `pk_` anahtarını **bir kez** taşır (SEC-090). Bot listesi sıralı, en çok 10; ana renk beyaz yazıyla en az 4,5:1 karşıtlık (API-051) |
| `POST …/{id}/widgets/{wdg}/rotate-key` | Owner, Editor + son 10 dk TOTP | Anahtarı döndür: yenisi bir kez gösterilir, eskisi hemen durur (karar: `docs/kararlar/2026-12-17-panel-widgetlar.md`) |
| `POST …/{id}/widgets/{wdg}/delete` | Owner, Editor; gövdede `confirm_name` (API-061) | Widget ve anahtarını sil |
| `GET …/{id}/widgets/{wdg}/embed` | Owner, Editor | Gömme kodunun parçaları: yayımlanmış (sabitlenmiş) en yeni `widget.js` sürümü, adresi ve `integrity` değeri (sabitlenmiş sürüm yoksa `loader: null`, kod üretilmez); anahtar öneki; doğrudan erişim açıksa barındırılan sayfa adresi (bağlantı ve QR için, API-070) |
| `GET …/{id}/conversations`, `GET …/{id}/conversations/{cnv}` | her üye | Maskeli konuşma listesi (imleçli; filtre `bot_id`, `feedback=down` en az bir 👎, `refused=true` en az bir ret; yarıda kalan cevap ret sayılmaz; `order=newest`) ve ayrıntısı (mesajlar en eskiden, imleçli; atıf başlığı ve yalnız http(s) bağlantısı; geri bildirim). Her metin çıkışta kurumun güncel öğrenci no deseniyle yeniden maskelenir; özne özeti dönmez; süresi dolmuş konuşma görünmez (karar: `docs/kararlar/2026-12-17-panel-konusmalar.md`) |
| `GET …/{id}/dashboard?days=7\|30` | her üye | Gösterge paneli: kurumun son 7 ya da 30 yerel günü (içerik saat dilimi). Soru, cevaplanan, ret (yarıda kalan ve bütçe dolunca yalnız arama sonucu verilen ayrı), 👍/👎, önbellek isabeti, token ve maliyet (token × ayarlı liste fiyatı; fiyat yoksa `null`), günlük dağılım, en çok atıf alan 5 belge, bot başına (konu kümeleri M10'a dek yerine; başlık maskelenir), ayın faturalanan ve ayrılmış (kapının saydığı) token'ı / kurum bütçesi (Redis yoksa `budget: null`). Süresi dolmuş konuşma sayılmaz (karar: `docs/kararlar/2026-12-17-panel-gosterge.md`) |
| `GET …/{id}/jobs`, `GET …/{id}/jobs/{job}` | her üye | Ingestion işlerinin durumu (imleçli liste; `bot_id` ve `state` filtresi). Hata kodu, çağıranın dilinde (TR/EN) iç ayrıntı içermeyen açıklamayla döner; `injection_flagged` uyarıdır (karar: `docs/kararlar/2026-12-10-is-durumu-ve-kuyruk.md`) |
| `POST …/{id}/audit/export` | Owner + son 10 dk TOTP | Dışa aktarma (gövde: `format` csv/jsonl ve liste filtreleri); `X-Audit-Export-Rows` satır sayısı; 100 000 satırı aşarsa 400 `export_too_large`; `ip_hash` ve özetler yok, metadata yalnız güvenli belirteçler, CSV formülleri etkisiz |

**Destek erişimi (personel)** (karar: `docs/kararlar/2026-12-07-destek-erisim-izinleri.md`). Platform kapısının arkasında; ayrıca geçerli izin gerekiyor, yoksa 404. Her erişim `support.accessed` olarak denetim kaydına yazılıyor; Owner'lara ilk erişimde ve sonra izin başına saatte en çok bir kez e-posta gidiyor; bildirim gönderilemezse erişim 503 (SEC-051).

| Uç | Yetki | Amaç |
|---|---|---|
| `GET /platform/api/support/grants` | personel | Kendisine verilmiş geçerli izinler |
| `GET /platform/api/support/institutions/{id}/members` | personel + `metadata` izni | Kurumun üyeleri |
| `GET /platform/api/support/institutions/{id}/bots` | personel + `metadata` izni | Kurumun botları |

## 2. Genel sözleşme

- **API-001 (MUST)** Sürümlü yollar (`/v1`); geriye dönük uyumsuz değişiklik yeni sürüm ister; eski sürüm en az 6 ay desteklenir ve `Deprecation`/`Sunset` başlıklarıyla duyurulur.
- **API-002 (MUST)** JSON (UTF-8), `snake_case`; zaman damgaları ISO 8601 UTC; kimlikler önekli dizge.
- **API-003 (MUST)** Hatalar RFC 9457 `application/problem+json`: `{type, title, status, code, request_id}`; `title` genel ve yerelleştirilmiş (`Accept-Language` TR/EN). Gövde doğrulaması düşen 422 cevabı `fields` ile hatalı alanların yolunu taşır (`settings.top_k`, `sample_questions.2`; en çok 20, değer yok, çağıranın uydurduğu anahtar yok), form alanı işaretleyebilsin. Kod listesi: `invalid_request`, `unauthorized`, `invalid_credentials` (panel girişi; var olan ve olmayan hesapta aynı, SEC-043), `invalid_mfa_code` (TOTP/kurtarma kodu, SEC-044), `step_up_required` (hassas işlem için son 10 dk içinde TOTP gerekir, SEC-045), `password_too_short`, `password_too_long`, `password_breached`, `password_invalid` (yeni parola SEC-042 politikasına uymuyor; davet kabulü ve parola değişikliği), `forbidden`, `last_owner` (son Owner düşürülemez/çıkarılamaz, SEC-049), `not_found`, `rate_limited`, `usage_limit_reached`, `budget_exhausted`, `origin_not_allowed`, `human_check_failed`, `payload_too_large`, `export_too_large` (denetim kaydı dışa aktarma sınırı; filtreyle daraltılır), `unsupported_type`, `archive_bomb` (açıldığında güvenli sınırları aşan arşiv), `empty_document` (boş ya da metinsiz yükleme), `storage_quota_exceeded` (kurumun depolama kotası doldu), `duplicate_document` (aynı dosya bu botta zaten var), `request_timeout` (yükleme gövdesi süresinde gelmedi), `slug_taken` (bot kısa adı kurumda kullanılıyor), `bot_limit_reached` (kurumun bot üst sınırı), `invalid_transition` (botun durumu bu geçişe izin vermiyor), `invalid_student_number_format` (öğrenci numarası deseni şablona uymuyor), `invalid_retention_days` (saklama süresi 1–90 gün dışında), `gap_resolved` (bilgi boşluğu zaten kapatılmış), `conflict`, `service_degraded`, `internal`.
- **API-004 (MUST)** Her yanıtta `X-Request-Id`; limitli uçlarda `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset`, aşımda `Retry-After`.
- **API-005 (MUST)** `sk_` ile yapılan yazma işlemleri `Idempotency-Key` başlığını destekler (24 sa).
- **API-006 (MUST)** Liste uçları imleç tabanlı sayfalama (`limit` ≤ 100, `cursor` opak ve imzalı). Sıra varsayılan olarak en eskiden; belge, iş ve inceleme kuyruğu listeleri `order=newest` ile en yeniden başlar (panel yeni yüklemeleri izler). İmleç sıraya da bağlıdır (karar: `docs/kararlar/2026-12-17-panel-kaynaklar.md`).
- **API-007 (MUST)** OpenAPI şeması uygulamadan üretilir; dış dokümantasyon (yalnız `/v1` kurum API'si ve widget gömme kılavuzu) **herkese açık** statik sitede yayımlanır (kullanıcı onaylı); `/admin/api` belgelenmez.

## 3. Sohbet kapısı uçları

| Uç | Amaç |
|---|---|
| `GET /v1/widget/{widget_id}/config` | `# PUBLIC ENDPOINT` — tema, dil, bot kartları (ad, ikon, açıklama, başlangıç soruları), aydınlatma bağlantısı. Gizli alan dönmez. Önbelleklenebilir (60 sn). |
| `POST /v1/widget/sessions` | `pk_` + Origin + Turnstile token → `{session_token, expires_at, usage: {remaining, resets_at}}` |
| `POST /v1/chat/messages` | Oturum token'ı; gövde `{conversation_id?, bot_id?, message, language?}` → **SSE** akışı |
| `POST /v1/chat/feedback` | `{message_id, rating, reason_code?, comment?}` |
| `DELETE /v1/chat/conversations/{id}` | Son kullanıcının kendi konuşmasını silmesi |
| `GET /v1/chat/sources/{citation_id}` | Atıf ayrıntısı (başlık, madde, tarih, URL, ≤ 1.000 karakter alıntı) — yalnız oturumun konuşmasındaki atıflar |

### 3.1 SSE olayları (`text/event-stream`)

| Olay | Veri | Not |
|---|---|---|
| `meta` | `{conversation_id, message_id, bot: {id, name}}` | İlk olay; bot seçilmeden `choose_bot` ile biten akışta `conversation_id` ve `bot` `null` |
| `routed` | `{bot, confidence, alternatives[]}` | Otomatik yönlendirme yapıldıysa |
| `choose_bot` | `{candidates[]}` | Yönlendirme emin değil; akış biter |
| `delta` | `{text}` | Doğrulanmış cümle(ler) (RAG-094) |
| `citations` | `[{id, n, title, article_no, page, date, url, snippet}]` | Cevap sonunda |
| `replace` | `{text, reason}` | Doğrulama ihlali; önceki metni değiştirir (RAG-102) |
| `suggest_switch` | `{bot, question}` | Başka bot önerisi (RAG-112); `question`, takip sorusunun tek başına anlaşılan (maskeli) hali, soru zaten öyleyse `null` |
| `notice` | `{code}` | ör. `pii_masked`, `degraded_mode` |
| `done` | `{usage: {remaining, resets_at}, refusal: bool, cached: bool}` | Son olay |
| `error` | `problem+json` alt kümesi | Akış sonlanır |

- **API-010 (MUST)** SSE bağlantısı 15 sn'de bir yorum satırıyla canlı tutulur; toplam süre ≤ 60 sn; istemci kesilirse üretim iptal edilir (token harcaması durur).
- **API-011 (MUST)** `message` 1–1.000 karakter; `bot_id` widget'ta olmayan bir bot ise 404.

## 4. Kurum API'si uçları (`sk_`)

| Uç | Kapsam |
|---|---|
| `POST /v1/bots/{bot_id}/messages` | `chat` — `{message, end_user_ref, conversation_id?, language?, stream?}`. `stream=true` ise SSE (§3.1), değilse tek JSON `{conversation_id, message_id, answer, citations, refusal, pii_masked, usage}`; `end_user_ref` (kurumun opak kullanıcı kimliği, zorunlu; yalnız HMAC'i tutulur) ile son kullanıcı limiti uygulanır. Sunucunun IP'si kişiyi göstermediği için IP tavanı burada yok |
| `POST /v1/bots/{bot_id}/sources/notes` | `sources:write` — `{external_id, title, body_markdown, pinned?}` |
| `PUT/DELETE /v1/bots/{bot_id}/sources/notes/{external_id}` | `sources:write` |
| `POST /v1/bots/{bot_id}/sources/files` | `sources:write` — ham gövde akışla (panel yüklemesi gibi), ad `X-Filename` ve isteğe bağlı başlık `X-Title` (yüzde kodlu), kimlik `X-External-Id` |
| `POST /v1/bots/{bot_id}/sources/pages` | `sources:write` — `{external_id, url, title, html \| text, published_at?, pinned?}` (CMS duyuru itme; en çok 500.000 karakter) |
| `DELETE /v1/bots/{bot_id}/sources/{external_id}` | `sources:write` |
| `POST /v1/bots/{bot_id}/crawl` | `sources:write` — botun açık bütün hedeflerini tara (ING-090 sınırı: bot başına saatte 3); yanıt `{"job_ids": [...]}`, süren tarama yeniden başlatılmaz |
| `GET /v1/jobs/{job_id}` | herhangi bir kapsam — iş durumu; anahtarın erişemediği botun işi 404 |

İtme uçları 202 ile `{source_id, external_id, document_id, version_no, outcome: created\|updated\|unchanged, awaiting_approval, job_id, warnings}` döner; gönderilen zaten en son sürümse 200 ve `unchanged`. `external_id`: harf ya da rakamla başlar, `A-Z a-z 0-9 . _ : ~ -`, en çok 200 karakter. `Idempotency-Key` tekrarı ilk cevabı `Idempotency-Replayed: true` ile verir; aynı anahtar başka istekle gelirse 422 `idempotency_key_reused`, ilki sürüyorsa 409 `request_in_progress`. Karar: `docs/kararlar/2026-12-20-kurum-api.md`.

- **API-020 (MUST)** API kullanımı aynı kota ve token bütçesine sayılır (kullanıcı onaylı).
- **API-021 (MUST)** Bot oluşturma/silme, üye ve anahtar yönetimi API'de **yoktur** (yalnız panel).

## 5. Widget

### 5.1 Gömme

```html
<script src="https://chat.<alan>/widget/v1/widget.js"
        integrity="sha384-…" crossorigin="anonymous"
        data-widget="wdg_…" data-key="pk_live_…" async></script>
```

- **API-030 (MUST)** `widget.js`: bağımlılıksız TypeScript, gzip < 10 KB; yalnızca yüzen düğmeyi ve tıklanınca barındırılan sohbet sayfasını iframe'de açar. Sayfanın global kapsamını kirletmez (tek `window.Justbot` nesnesi: `open()`, `close()`, `ask(text)`); Shadow DOM ile stil yalıtımı; düğme konumu ve renk tema ayarından.
- **API-031 (MUST)** Sohbet arayüzünün tamamı iframe içindeki barındırılan sayfadadır; ana sayfaya kullanıcı metni ya da cevap yazılmaz.
- **API-032 (SHOULD)** Düğme tembel yüklenir: iframe ve sohbet varlıkları ilk tıklamada indirilir (sitenin performansını etkilememek için).
- **API-033 (MUST)** Düğmenin teması `GET https://chat.<alan>/widget/v1/config/{widget_id}` ile okunur (`primary_color`, `on_primary`, `position`, `default_language`). Uç yalnız `Origin`'i widget'ın izinli sitelerinden biriyle birebir eşleşen isteğe cevap verir (`Access-Control-Allow-Origin: <o origin>`, `Vary: Origin`); diğerleri genel 404 alır ve düğme çizilmez; uç kendi IP sınırını taşır ve sınır aşılınca betik düğmeyi varsayılan görünümle çizer. Her `widget.js` sürümü `/widget/<sürüm>/widget.js`'te kalır; yayımlanmış sürüm değişmez (`widget/loader-release.json`). İsteğe bağlı snippet öznitelikleri: `data-bot`, `data-lang`. Sürüm politikası ve köprü mesajları: karar kaydı 2026-12-15-widget-yukleyici; kılavuz `docs/runbooks/widget-gomme.md`.

### 5.2 Barındırılan sohbet sayfası

- Adres: `https://chat.<alan>/w/{widget_id}` (link ve QR olarak da paylaşılır; mobil WebView bu adresi açar). `?bot=` ile doğrudan bota, `?lang=` ile dile gidilebilir.
- **API-040 (MUST)** Tek dosya TS uygulaması, framework'süz ya da çok hafif (Preact düzeyi) — paket < 60 KB gzip.
- **API-041 (MUST)** Mobil WebView uyumu: yalnızca standart web API'leri; `window.open` yerine normal bağlantı; güvenli alan (safe-area) kenar boşlukları; klavye açılınca giriş alanı görünür kalır.

### 5.3 UX davranışları [D]

| Durum | Davranış |
|---|---|
| İlk açılış | Kurum logosu/adı, aydınlatma notu (SEC-131), bot kartları (ad, ikon, tek satır açıklama) ve üstte "Ne sormak istiyorsun?" kutusu. Tek botlu widget'ta kart ekranı yok, doğrudan sohbet + 3 başlangıç sorusu. |
| Yazarken | Karakter sayacı 900'den sonra görünür; Enter gönderir, Shift+Enter satır. |
| Cevap gelirken | "Kaynaklar taranıyor…" göstergesi → akışla gelen metin; "durdur" düğmesi. |
| Cevap | Metin içinde `[1]` gibi numaralı atıf rozetleri; altında kaynak kartları (belge adı · madde · tarih); karta tıklayınca alıntı paneli ve (varsa) orijinal sayfa bağlantısı. Duyuru kaynaklıysa tarih vurgulu. |
| Yönlendirme | Üstte "🏠 Yurt Asistanı yanıtlıyor · değiştir". `choose_bot` → seçenek düğmeleri. `suggest_switch` → "Bu soru Erasmus Asistanı'nın konusu, geçelim mi? [Geç]". |
| Ret | Dürüst metin + birim iletişim kartı (e-posta/telefon/bağlantı) + varsa "şunlara bakabilirsiniz" kaynakları. |
| Geri bildirim | Her cevapta 👍/👎; 👎 → neden seçenekleri + isteğe bağlı kısa yorum. |
| Limit | Kalan hak ≤ 3 olunca küçük gösterge; dolunca giriş kapanır: "Soru hakkınız doldu, saat 14:00'te yenilenir." |
| Bozulma | `degraded_mode` → "Şu an cevap oluşturamıyorum, ilgili kaynaklar:" + kaynak kartları. |
| Gizlilik | Menüde "Bu konuşmayı sil", "Aydınlatma metni". `pii_masked` → bir kerelik uyarı. |
| Dil | Arayüz dili sayfa `lang`'ından ya da tarayıcıdan (TR/EN); menüden değiştirilebilir. Cevap dili soru dilini izler. |

- **API-050 (MUST)** Erişilebilirlik WCAG 2.1 AA: klavyeyle tam kullanım, odak tuzağı (açıkken) ve Esc ile kapanış, akış metni için `aria-live="polite"`, kontrast ≥ 4.5:1, ekran okuyucuda atıf rozetleri anlamlı etiketli, `prefers-reduced-motion` desteği. **Kabul:** axe-core otomatik denetiminde 0 ciddi ihlal + elle klavye turu.
- **API-051 (MUST)** Tema: kurum ana rengi, logo, açık/koyu mod (`prefers-color-scheme`); kontrast kontrolü yetersiz renkleri reddeder.
- **API-052 (MUST)** Tüm kullanıcıya görünen metinler i18n dosyalarında (TR + EN); kodda gömülü metin yok.

## 6. Yönetim paneli

React + TypeScript + Vite, `@tanstack/react-query`, form doğrulaması şema tabanlı (zod), panel ile API aynı origin.

### 6.1 Ekranlar

| Ekran | İçerik | Rol |
|---|---|---|
| Giriş / 2FA kurulumu / kurtarma | SEC-040…048 | — |
| Gösterge paneli | Son 7/30 gün: soru sayısı, cevaplanan/ret oranı, 👍 oranı, önbellek isabeti, token ve maliyet, bütçe doluluğu, en çok sorulan konular | Hepsi |
| Botlar | Liste, durum (taslak/yayında/duraklatıldı), son yayın kapısı sonucu | Hepsi |
| Bot ayrıntısı › Kaynaklar | Dosyalar (iş durumu, kalite raporu ING-025), notlar (Markdown editör), tarama hedefleri, ortak mevzuat koleksiyonları (aç/kapat), inceleme kuyruğu (ING-041) | Editor+ |
| Bot ayrıntısı › Ayarlar | Ad, açıklama, örnek sorular, diller, birim iletişim bilgisi, duyuru süresi, top_k, ton | Editor+ |
| Bot ayrıntısı › Test konsolu | Taslak içerikle canlı deneme; her cevapta atıflar + iz özeti (pipeline, skorlar, süreler) | Editor+ |
| Bot ayrıntısı › Yayın | Yayın kapısı sonuçları (Spec 06 §7), "Yayınla" (kapı geçtiyse), Owner için gerekçeli aşma | Editor+ / Owner |
| Bilgi boşlukları | Cevaplanamayan soru kümeleri + "not ekleyerek kapat" | Editor+ |
| Çelişki uyarıları | Yan yana kaynaklar, çöz/yok say | Editor+ |
| Son taramada değişenler | ING-094 | Hepsi |
| Konuşmalar | Maskeli konuşma listesi ve ayrıntı, 👎 filtreleri | Hepsi |
| Widget'lar | Bot seçimi ve sırası, izinli origin'ler, tema önizlemesi, otomatik yönlendirme, kullanım limiti, gömme kodu + QR | Editor+ |
| API anahtarları | `sk_` oluştur/iptal/döndür, kapsam, IP allowlist, son kullanım | Owner |
| Üyeler | Davet, rol, çıkarma, oturumlar | Owner |
| Alan adları | Doğrulama talimatı (DNS TXT / meta), durum | Owner |
| Denetim kaydı | Filtrelenebilir, dışa aktarılabilir | Owner |
| Kurum ayarları | Saklama süresi, öğrenci no deseni, aydınlatma metni bağlantısı, destek erişimi | Owner |

- **API-060 (MUST)** Panel her ekranda rol yetkisini arayüzde de gizler, ama yetki **her zaman sunucuda** zorlanır (SEC-002); arayüz gizlemesi güvenlik sınırı değildir.
- **API-061 (MUST)** Yıkıcı işlemler (bot silme, anahtar iptali, üye çıkarma) adı yazarak onay ister; tarayıcı `confirm()` iletişim kutusu kullanılmaz.

## 7. Mobil

- **API-070 (MUST)** v1 mobil entegrasyon = barındırılan sayfayı WebView'da açmak; kılavuz (iOS `WKWebView`, Android `WebView`) dokümantasyonda. Bu kullanım widget ayarında **"doğrudan erişim"** açık olmasını gerektirir (SEC-092 katman 3; link/QR ile aynı mod).
- Native SDK v2.
