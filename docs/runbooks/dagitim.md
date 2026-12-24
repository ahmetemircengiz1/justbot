# Dağıtım (staging / prod)

Kaynak: Spec 07 §3, karar `docs/kararlar/2026-12-21-prod-kenar.md`. Sunucu kurulumu barındırma kararından (OPEN-1) sonra tamamlanacak.

## Ön koşullar (sunucu, OPEN-1 sonrası)

- 443 yalnız Cloudflare aralıklarından (`deploy/caddy/cloudflare-ranges.env`), 80 aynı; SSH yalnız anahtarla, root ve parola girişi kapalı, IP allowlist ya da WireGuard; otomatik güvenlik güncellemeleri; NTP.
- Docker daemon: `"userland-proxy": false` (`/etc/docker/daemon.json`); yoksa Caddy her bağlantıyı ağ geçidinden gelmiş görür ve Cloudflare denetimi bütün trafiği keser. Sunucuya yalnız A kaydı (IPv4); edge ağı IPv6'sız.
- `API_HOST`, `CHAT_HOST`, `PANEL_HOST` birbirinden farklı olmalı (Caddy aynı adresi iki kez kabul etmez).
- `JUSTBOT_RERANKER_IMAGE` reranker profili kapalıyken de dolu olmalı (compose bütün servislerin değişkenlerini okur).
- Cloudflare: SSL modu Full (strict); origin sertifikası ve anahtarı `CADDY_ORIGIN_CERT_DIR` içinde `origin.pem` / `origin.key` (yalnız root okur).
- `.env`: `.env.example`'daki bütün değerler; `JUSTBOT_ENV=staging|prod`, `API_HOST`, `CHAT_HOST`, `PANEL_HOST`. İmaj digest'leri `.env`'de değil: sürümün `release.env` dosyasından `deploy.sh` yönetir.
- Sunucuda repo `/srv/justbot`'ta, salt okunur deploy anahtarıyla klonlu; `deploy` kullanıcısı Docker'ı çalıştırabilir. Durum dizini `/var/lib/justbot/releases` (`current.env`/`.ref`, `previous.env`/`.ref`).
- İmajlar özel GHCR paketleri: `deploy` kullanıcısı bir kez `docker login ghcr.io` yapar (yalnız `read:packages` yetkili bir token; parola yöneticisinde saklanır, repoya ya da `.env`'e girmez).

## Sürüm kesme (OPS-020)

1. `VERSION`'ı yeni SemVer'e al ve herkese açık API şemasını yenile (`python scripts/public_api_docs.py export`; şema sürümü taşır, test eşitliği denetler); `CHANGES.md`'de `## Yayımlanmamış` altındakiler `## X.Y.Z — YYYY-MM-DD` başlığına taşınır, `## Yayımlanmamış` boş kalır. Bu bir PR'dır (CI yeşil, merge commit).
2. `main`'de: `git tag vX.Y.Z && git push origin vX.Y.Z` (etiketli commit `main`'de değilse hat durur).
3. `Release` iş akışı: etiket = `VERSION` ve `CHANGES` başlığı → tam suite (`ci.yml`) → dört imaj (backend, parser, reranker, postgres) → trivy (düzeltilebilir HIGH/CRITICAL varsa durur) + SBOM → GHCR'a digest'le → GitHub release (`release.env` + SBOM'lar) → staging (sunucu tanımlıysa) + duman testi.
4. Staging'de kontrol, sonra **elle**: Actions → "Promote to production" → etiket. Yalnız staging işi o etiketin release koşusunda başarılı olduysa çalışır. (Özel depoda ortam onayı ücretli; elle çalıştırma onay adımıdır.)

İlk sürümden önce GitHub depo değişkenleri: `STAGING_HOST`, `STAGING_KNOWN_HOSTS`, `STAGING_API_HOST`, `PROD_HOST`, `PROD_KNOWN_HOSTS`, `PROD_API_HOST`; secret'lar `STAGING_SSH_KEY`, `PROD_SSH_KEY` (OPEN-1 sonrası). Tanımlı değilken staging/prod işleri atlanır, imajlar ve release yine oluşur.

## Dağıtım (OPS-022)

```bash
deploy/release/deploy.sh release.env
```

Sırasıyla: `release.env` yalnız dört digest'li imaj satırı mı (değilse durur) → yedek kontrol noktası (`pgbackrest backup --type=incr`) → `pull` → `migrate` (owner rolüyle `alembic upgrade head`) → `up -d` → `/health/deep` 5 dk içinde yeşil. Bir adım başarısızsa sonrakine geçilmez; yeşil değilse önceki sürüm (commit'i ve digest'leri) kendiliğinden geri gelir ve iş akışı kırmızı biter. Promote, release koşusunun `release-env` artefaktını kullanır (90 gün saklanır; daha eskiyse yeni sürüm kesilir). İlk sağlıklı dağıtım durum dizinine `deployed` yazar; ondan önce yedek kontrol noktası atlanır (henüz depo yok) ve başarısız ilk dağıtım yeniden denenebilir. İlk dağıtımdan sonra `deploy/compose.sh exec postgres pgbackrest stanza-create` (`yedekleme.md`). Durum dizini (`/var/lib/justbot/releases`) sunucu yedeğinin parçasıdır; silinirse elle geri yazılır.

GitHub'da korunan etiket/ruleset kuralları özel depoda ücretli: bu yüzden iki denetim iş akışlarının içinde, `main`'den çalışan kopyada yapılır (promote yalnız `main`'den, release koşusunun commit'i `main`'de olmalı).

Sunucudaki her compose komutu `deploy/compose.sh` ile: `.env` + çalışan sürümün digest'leri + prod dosyaları (`JUSTBOT_MONITORING=1` ile izleme katmanı da).

## Kontrol

- `curl -sS -o /dev/null -w '%{http_code}' https://$API_HOST/health` → 200
- Kenardan `https://$API_HOST/health/deep` ve `/metrics` → 404 (iç uç)
- Cloudflare dışından doğrudan sunucu IP'sine bağlantı → reddedilir

## Geri dönüş (OPS-023)

```bash
deploy/release/deploy.sh rollback
```

Önceki sürümün digest'leri (`previous.env`) geri gelir; şema geri alınmaz (migration'lar önce ekle, sonra kullan, en son kaldır kuralıyla geriye uyumlu).
