# Kiracı sızıntısı şüphesi

**Seviye:** P1, her zaman. Bir kurumun verisi (belge, cevap, konuşma, ayar) başka bir kurumda göründü ya da göründüğünden şüpheleniliyor. Kaynak: P3 (kiracı izolasyonu mutlak), SEC-002, SEC-136.

## İlk 15 dk

1. **İlgili uçları kapat.** Hangi yüzey (widget sohbeti, kurum API'si, panel) belli ise:
   - tek widget: durum "kapalı"; tek kurum: askıya al (`README.md` → acil durdurma);
   - yüzeyin tamamı: kenarda kapat. `deploy/caddy/Caddyfile` içinde ilgili `handle` bloğuna en üste `respond 503` ekle ve konteyneri yeniden yarat: `deploy/compose.sh up -d --force-recreate caddy` (Caddy'nin yönetim API'si kapalıdır, `caddy reload` çalışmaz; dosya tek dosya olarak bağlıdır, yeniden yaratmak yeni içeriği garanti eder). Ardından dışarıdan `curl -sS -o /dev/null -w '%{http_code}' https://<host>/<yol>` → `503` olduğunu gör. Değişiklik olay kaydına; olay bitince geri alınır.
   - LLM üzerinden sızıntı şüphesi (önbellek, cevap): platform yalnız-arama modu da açılır.
2. **Kanıtı koru:** ilgili zaman aralığının logları (`deploy/compose.sh logs --since … > olay-<tarih>.log`, sunucuda, yetkili dizinde), yedeklerin silinmemesi (pgBackRest saklama süresi yeterli mi bak). Kanıt kişisel veri içerebilir: yalnız olay ekibi erişir.

## İnceleme

- `tests/test_tenant_isolation.py` en son sürümde geçiyor mu? Yeni eklenen bir tablo/uç kanaryasız mı kaldı?
- Postgres'te RLS: sonuç boş olmalı. Süper kullanıcıyla koşulur (`deploy/compose.sh exec postgres psql -U postgres -d justbot`); kısıtlı rol katalogda tablo gizlemez ama alışkanlık bu olsun. RLS'si açık ama zorunlu olmayan her tablo (kullanıcılar, oturumlar dahil) ve `institution_id` taşıyıp RLS'si hiç açılmamış tablo listelenir:
  ```sql
  SELECT c.relname FROM pg_class c
   WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace
     AND ((c.relrowsecurity AND NOT c.relforcerowsecurity)
          OR (NOT c.relrowsecurity AND EXISTS (
                SELECT 1 FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attname = 'institution_id' AND NOT a.attisdropped)));
  ``` Uygulama rolünün `BYPASSRLS` taşımadığı: `python manage.py db-bootstrap` yeniden uygular.
- Önbellek: anahtar kiracı/bot/içerik sürümü taşıyor mu (RAG-070); şüphede ilgili kurumların önbelleği boşaltılır.
- Denetim zinciri doğrulaması (`denetim-zinciri-dogrulama.md`).

## Bildirim (SEC-136)

- Etkilenen kurumlara **24 saat içinde** yazılı bildirim: ne oldu, hangi veri, hangi aralık, ne yapıldı. Kişisel veri varsa KVKK bildirim yükümlülüğü kurumla birlikte değerlendirilir.

## Sonra

- Kök neden düzeltilir, düzeltme olmadan kırılan regresyon testi eklenir; uçlar ancak bundan sonra açılır. Olay kaydı zorunlu.
