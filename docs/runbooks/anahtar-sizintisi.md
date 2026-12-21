# `sk_` anahtarı sızıntısı

**Seviye:** P1 (bir kurumun API'sine yetkisiz erişim). Kaynak: SEC-040, SEC-063, API-006.

## Adımlar (ilk 15 dk)

1. **İptal:** kurumun Owner'ı panel → API anahtarları → "İptal et" (`POST /admin/api/institutions/{kurum}/api-keys/{anahtar}/revoke`). İptal anında geçerli; anahtar yalnız öneki ile görünür (`sk_live_ab12…`), tam değer hiçbir yerde saklanmaz. Kurum ulaşılamıyorsa platform admin kurumu askıya alır (`POST /platform/api/institutions/{kurum}/suspend`) ve kurumla konuşur.
2. Entegrasyon devam edecekse **yeni anahtar** (`POST /admin/api/institutions/{kurum}/api-keys`). Sızıntıda döndürme (`…/rotate`) kullanılmaz: eski anahtarı geçiş süresi boyunca geçerli bırakır. Yeni değer yalnız bir kez gösterilir, kurumun secret deposuna girer, sohbete/e-postaya yazılmaz.
3. Sızıntı yeri (depo, log, ekran görüntüsü) temizlenir; git geçmişindeyse anahtar zaten iptal edildiği için geçmişi yeniden yazmak zorunlu değil.

## Kullanım incelemesi

- Panel → Denetim kaydı: `api_key.*` olayları (oluşturma, döndürme, iptal; kim, ne zaman).
- Anahtarla yapılan istekler istek başına loglanmaz (kullanıcı verisi yok); iz bırakanlar: izin verilmeyen adresten gelen çağrı `api_key_address_refused key=<anahtar kimliği>` (`deploy/compose.sh logs --since 72h api | grep api_key_address_refused`), anahtarın sohbet cevapları `query_traces` (kanal "api") ve kullanım raporu.
- Kaynak değişiklikleri (`/v1/bots/{bot}/sources/*`): panel → Kaynaklar → son değişenler; beklenmeyen belge varsa `zararli-icerik.md`.
- Maliyet: panel → Gösterge → kullanım raporu, anahtarın aktif olduğu günler.

## Bildirim

- Kuruma (Owner) yazılı bildirim: ne zaman, hangi önek, ne yapıldı, ne görüldü. Başka kurumun verisine erişim şüphesi varsa `kiraci-sizintisi.md`.
- Olay kaydı `docs/olaylar/`.
