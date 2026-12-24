# Herkese açık API dokümantasyonu (API-007)

## Bağlam
API-007: OpenAPI şeması uygulamadan üretilir. Herkese açık statik sitede yalnız `/v1` kurum API'si ve widget gömme kılavuzu yayımlanır (kullanıcı onaylı); `/admin/api` belgelenmez. Üretimde `/docs` ve `/openapi.json` kapalıdır (SEC: web).

## Karar
- `scripts/public_api_docs.py export` uygulamanın şemasından yalnız `institution-api` etiketli `/v1` uçlarını ve onların eriştiği modelleri alır, `docs/api/openapi-v1.json` olarak commit'lenir. Model adlarındaki modül yolu (`app__routers__…`) silinir: kodun düzenini söylememeli. Kimlik doğrulama `Bearer sk_…` olarak eklenir.
- Bir koruma (`check`) panel, widget iç uçları, `/health`, `/metrics`, `x-internal-token` ya da modül yolu görürse yayını durdurur. Backend testi commit'lenmiş şemanın uygulamanınkiyle birebir aynı olduğunu doğrular: bir uç değişip şema yenilenmezse CI kırılır.
- `build` yalnız standart kütüphaneyle düz HTML üretir: API sayfası, gömme kılavuzu (`docs/runbooks/widget-gomme.md`; `<!-- internal -->` blokları çıkarılır), `openapi.json`, stil. Sayfa CSP'si hiçbir betiğe izin vermez; şemadan ve kılavuzdan gelen her metin kaçışlanır.
- Yayın yeri barındırma kararına (OPEN-1) bırakıldı; çıktı hazır.

## Alternatifler
- Swagger UI / Redoc: dış JavaScript ve CDN; sıkı CSP ile yayınlamak zor. Reddedildi; şema dosyası yine yayımlanır, isteyen kendi aracında açar.
- Üretimde `/docs`'u yalnız `/v1` için açmak: uygulamaya yeni bir açık uç ekler. Reddedildi.
- Ayrı bir genel kılavuz dosyası: iki kopya zamanla ayrışır. Reddedildi; tek dosya, iç bloklar işaretli.

## Sonuçlar
- `/v1` kurum API'sine dokunan her PR şemayı yeniden üretir (`python scripts/public_api_docs.py export`).
- Kılavuza iç bilgi eklenirken `<!-- internal -->` işareti şarttır; test, kararlar ve sürüm dosyası yollarının sitede görünmediğini denetler.
