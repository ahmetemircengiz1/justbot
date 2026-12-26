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

## Ek inceleme 1: 7 bulgu, düzeltildi

- Yanlış yazılmış ya da kapanmamış `internal` işareti iç bloğu yayımlıyordu → artakalan işaret derlemeyi durdurur; derlenen sayfalar iç yollar (`backend/`, `docs/kararlar`…) için de denetlenir.
- `build --out` verilen dizini koşulsuz siliyordu → yalnız `build/` altı ya da repo dışı, ve yalnız daha önceki bir derlemenin (işaret dosyası) dizini boşaltılır.
- Girintili başlayan listede bozuk HTML; kod bloğundaki yorumlar siliniyordu; kalın yazı kod içeremiyordu → düzeltildi.
- İki modelin aynı açık adı alması birini sessizce eziyordu → reddedilir.
- `stream: true` cevabı (`text/event-stream`) belgelenmemişti → uçta belgelendi.
- `authorization` başlığı isteğe bağlı parametre gibi görünüyordu → güvenlik şemasında kalır, parametre listesinden çıkarıldı.
- Kılavuzdaki kaynak yolu iç bloğa alındı; sürüm yükseltilirken şemanın yenilenmesi dağıtım kılavuzuna yazıldı.

## Ek inceleme 2: 2 bulgu, düzeltildi

- İki geçiş kod bloğunu farklı tanıyabiliyordu (satır başında bölünmez boşluk): aynı kural kullanılır; derlenen sayfada görünen bir `internal` işareti de derlemeyi durdurur.
- Akış olaylarının adları yanlıştı (`refusal` yok, `notice` eksikti) → düzeltildi, şema yenilendi.


## Ek inceleme 3: temiz
