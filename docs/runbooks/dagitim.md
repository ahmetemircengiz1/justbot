# Dağıtım (staging / prod)

Kaynak: Spec 07 §3, karar `docs/kararlar/2026-12-21-prod-kenar.md`. Sunucu kurulumu barındırma kararından (OPEN-1) sonra tamamlanacak.

## Ön koşullar (sunucu, OPEN-1 sonrası)

- 443 yalnız Cloudflare aralıklarından (`deploy/caddy/cloudflare-ranges.env`), 80 aynı; SSH yalnız anahtarla, root ve parola girişi kapalı, IP allowlist ya da WireGuard; otomatik güvenlik güncellemeleri; NTP.
- Docker daemon: `"userland-proxy": false` (`/etc/docker/daemon.json`); yoksa Caddy her bağlantıyı ağ geçidinden gelmiş görür ve Cloudflare denetimi bütün trafiği keser. Sunucuya yalnız A kaydı (IPv4); edge ağı IPv6'sız.
- `API_HOST`, `CHAT_HOST`, `PANEL_HOST` birbirinden farklı olmalı (Caddy aynı adresi iki kez kabul etmez).
- `JUSTBOT_RERANKER_IMAGE` reranker profili kapalıyken de dolu olmalı (compose bütün servislerin değişkenlerini okur).
- Cloudflare: SSL modu Full (strict); origin sertifikası ve anahtarı `CADDY_ORIGIN_CERT_DIR` içinde `origin.pem` / `origin.key` (yalnız root okur).
- `.env`: `.env.example`'daki bütün değerler; `JUSTBOT_ENV=staging|prod`, `API_HOST`, `CHAT_HOST`, `PANEL_HOST`, `JUSTBOT_*_IMAGE` (digest).

## Dağıtım

```bash
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml pull
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --no-build
```

`migrate` servisi önce çalışır (owner rolüyle `alembic upgrade head`); api sağlıklı olmadan Caddy başlamaz.

## Kontrol

- `curl -sS -o /dev/null -w '%{http_code}' https://$API_HOST/health` → 200
- Kenardan `https://$API_HOST/health/deep` → 404 (iç uç)
- Cloudflare dışından doğrudan sunucu IP'sine bağlantı → reddedilir

## Geri dönüş

`.env`'deki `JUSTBOT_*_IMAGE` önceki digest'e alınır, aynı iki komut çalıştırılır (migration'lar geriye uyumlu, OPS-023).
