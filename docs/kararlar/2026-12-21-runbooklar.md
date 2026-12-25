# Runbook'lar ve olay şablonu (#162)

Tarih: 2026-12-21 · Gereksinimler: OPS-070, OPS-071, OPS-072, OPS-073, SEC-063, SEC-136

## Bağlam

OPS-071 dokuz olay için runbook istiyor; kabul ölçütü her runbook'un gerçek komut ve uçlara atıf yapması. Yazarken iki boşluk çıktı: kurumun aylık token bütçesini (maliyet olayının ana kolu) değiştiren bir uç yoktu, ve zararlı belgeyi "karantinaya alan" ayrı bir durum yok.

## Karar

- `docs/runbooks/` altında olay başına bir dosya ve bir dizin (`README.md`: seviyeler, acil durdurma anahtarları); `docs/olaylar/SABLON.md` suçlamasız değerlendirme şablonu.
- `tests/test_runbooks.py`: Spec 07'nin her runbook'u var ve runbook'larda geçen her `/admin/api` ve `/platform/api` ucu yönlendiricilerde gerçekten var (yol değişirse test kırılır).
- **Yeni uç:** `PUT /platform/api/institutions/{kurum}/budget` (platform admin; `monthly_token_budget`, 0 = platform varsayılanı); denetim kaydına `institution.budget_changed` eski ve yeni değerle. Bot başına günlük bütçe için panel ayarı eklenmedi; tek botta duraklatma ve widget soru hakkı yeterli.
- Karantina durumu yok (OPEN): runbook önce kanıtı (kaynak URL, sürümler, sunulan parçalar) olay dizinine alır, sonra belgeyi siler; bot duraklatıldığı için arada sunulmaz.

## Alternatifler

- Bütçeyi SQL ile değiştirmek: denetim kaydı yok, üretim satırına elle dokunmak; reddedildi.

## Sonuçlar

- Runbook'lar koda bağlı kaldı; uç adı değişirse CI kırmızı.

## Ek inceleme 1: 6 bulgu, düzeltildi

- Caddy yönetim API'si kapalı, `caddy reload` çalışmaz: konteyner yeniden yaratılır ve 503 dışarıdan doğrulanır.
- RLS sorgusu RLS'si hiç açılmamış tabloyu göstermiyordu: `institution_id` taşıyan her tablo için açık **ve** zorunlu olma denetlenir.
- Bot günlük bütçesinin ayarı yok: runbook'tan çıkarıldı. Kurum aylık bütçesinin ucu yoktu: eklendi (yukarıda).
- LLM runbook'u `llm_quota`'yı sağlayıcı kotası sanıyordu: bayraklar türüne göre ayrıldı, `llm_quota` bizim bütçemiz.
- Zararlı içerik runbook'u kanıtı silmeden önce saklamıyordu: önce kanıt.

## Ek inceleme 2: 4 bulgu, düzeltildi

- Yeni RLS sorgusu `institution_id` taşımayan tabloları (kullanıcılar, oturumlar) atlıyordu: RLS'si açık ama zorunlu olmayan **her** tablo ve RLS'si hiç açılmamış kiracı tablosu listelenir; `information_schema` yerine `pg_attribute` (rol yetkisine bağlı değil). Test sorguyu çalıştırır ve boş bekler.
- Panel parça metnini ve kaynak adresini göstermiyor: kanıt süper kullanıcıyla SQL ile alınır; sorguyu test çalıştırır.
- `llm_quota` defterin okunamaması (Redis yok) da olabilir: `/health/deep` ile ayrılır.

## Ek inceleme 3: 1 bulgu, düzeltildi

- Kanıt sorgusu hata ya da boş sonuçla sessizce geçebilir, ardından geri dönüşsüz silme gelirdi: `ON_ERROR_STOP=1` ve "satır yoksa silme" adımı.
