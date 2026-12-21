# Üretim kenarı: Caddy, Cloudflare ve prod compose katmanı (#156)

Tarih: 2026-12-21 · Gereksinimler: OPS-001, OPS-010, OPS-021, SEC-110

## Bağlam

Temel `docker-compose.yml` zaten sertleştirilmiş (salt okunur kök, `cap_drop: ALL`, iç ağlar). Eksik olanlar: dışa açılan tek servis, yayımlanmış imajlarla çalışma ve gerçek ziyaretçi adresinin güvenilir biçimde okunması.

## Karar

- **Katman:** `deploy/docker-compose.prod.yml` temel dosyanın üstüne gelir; staging ve prod aynı dosyayı kullanır, yalnız `.env` farklıdır. İmajlar sürüm hattının yazdığı `@sha256:` değişkenlerinden gelir (değişken yoksa compose başlamaz).
- **Caddy tek yayımlanan servis** (80/443). Ziyaretçinin TLS'i Cloudflare'de biter; Caddy Cloudflare origin sertifikasıyla (Full strict) sunar. Sertifika salt okunur bağlanır, ACME durumu tutulmaz (`/data` tmpfs).
- **Yalnız Cloudflare:** sunucu güvenlik duvarı 443'ü yalnız Cloudflare aralıklarına açar (OPEN-1 sonrası runbook); Caddy de aynı listeyle diğer bağlantıları keser (savunma derinliği).
- **Ziyaretçi adresi:** Caddy, yalnız Cloudflare'den gelen bağlantıda `CF-Connecting-IP`'yi okur ve api'ye `X-Forwarded-For` olarak yalnız bu çözülmüş adresi geçer. api yalnız Caddy'nin sabit adresine (172.30.0.2) proxy olarak güvenir; ziyaretçinin gönderdiği başlık kullanılmaz.
- `/health/deep` ve `/metrics` kenardan 404; sunucu içinden okunur.
- Caddy kök kullanıcıyla ama yalnız `NET_BIND_SERVICE` yetkisiyle, salt okunur kökle çalışır.

## Alternatifler

- Let's Encrypt (ACME): kalıcı yazılabilir `/data` ister ve Cloudflare proxy arkasında gereksiz; reddedildi.
- Caddy'yi yüksek portta kullanıcısız çalıştırmak: port eşlemesiyle mümkün, ama imajın kullanıcı/izin düzeni değişir; ilk sürümde yetki tek yetenekle sınırlandı.

## Sonuçlar

- Cloudflare aralıkları `deploy/caddy/cloudflare-ranges.env`'de; her dağıtımdan önce kontrol edilir.
- Sunucuya özgü adımlar (SSH, güvenlik duvarı, NTP) barındırma kararından (OPEN-1) sonra `docs/runbooks/dagitim.md`'ye eklenecek.
- Doğrulama: `docker compose ... config -q` ve `caddy validate` (geçici sertifikayla) yerelde geçti; `backend/tests/test_compose_prod.py` kuralları kilitler.

## Ek inceleme 1: 6 bulgu, hepsi düzeltildi ya da belgelendi

- Caddy'nin sabit adresini api dinamik olarak alabiliyordu: dinamik adresler yalnız üst yarıdan (`ip_range`).
- Göreli yollar `deploy/` yerine depo kökünden çözülüyordu: `./deploy/caddy/...`.
- Docker'ın userland proxy'si açıkken her bağlantı ağ geçidinden görünür ve Cloudflare denetimi her şeyi keserdi: runbook'ta `userland-proxy: false` ve yalnız IPv4 ön koşulu.
- Reranker profili kapalıyken de imaj değişkeni zorunlu: bilerek böyle (sürüm hattı hep üretir), dosyada ve runbook'ta yazıyor.
- Üç host aynı olamaz: runbook ve Caddyfile'da yazıyor.
- 80. port her Host'u yönlendiriyordu: yalnız bilinen hostlar ve yalnız Cloudflare'den; gerisi kesiliyor.

## Ek inceleme 2: 1 bulgu, düzeltildi (önemli)

Caddy yönergeleri sabit bir sıraya göre çalıştırır: `redir` `abort`'tan önce, `abort` ise `reverse_proxy`'den sonra gelir. Yani Cloudflare denetimi hiç devreye girmiyordu; 80'de yönlendirme, 443'te api'ye vekâlet önce yapılıyordu. İki blok da sırayı koruyan `route { }` içine alındı. `caddy adapt` çıktısıyla doğrulandı: 443'te `abort → respond 404 → reverse_proxy`, 80'de `abort → 308`. Test bu yapıyı kilitliyor.

## Ek inceleme 3: bulgu yok
