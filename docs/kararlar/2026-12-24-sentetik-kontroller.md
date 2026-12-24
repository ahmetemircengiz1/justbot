# Saatlik sentetik kontroller (OPS-033)

## Bağlam
OPS-033 saatlik üç kontrol ister: uçtan uca sohbet, kiracı izolasyonu sondası, güvenlik başlıkları. Spec 07 §5.4'te izolasyon sondasının başarısızlığı P1. `2026-12-21-zamanlanmis-isler.md` bunu "dış izleme gerekir, barındırma kararıyla (OPEN-1)" diye açık bırakmıştı. Barındırma kararı ertelendi, ama kontrolün kendisi barındırmadan bağımsız yazılabilir.

## Karar
- Sunucuda (yedekleme gibi) bir systemd zamanlayıcısı `deploy/synthetic/probe.py`'yi saatte bir çalıştırır. Betik yalnız standart kütüphane kullanır ve **kenardan** (Cloudflare → Caddy → api) geçer, yani ziyaretçinin yolunu sınar. Sonuçlar node-exporter textfile'ına, alarmlar Prometheus'a gider.
- İki sentetik kurum: A'nın yalnız `chat` kapsamlı anahtarı kendi botuna sabit bir soru sorar (önbellek sayesinde ilk sorudan sonra maliyeti yok), sonra B'nin botuna sorar ve **yalnız 404** kabul eder (403 bile botun varlığını söyler).
- Başlık kontrolü: HSTS, `nosniff`, CSP'de `frame-ancestors` (API'de ayrıca `default-src 'none'`), Referrer-Policy; sürüm söyleyen `Server` ya da `X-Powered-By` yok.
- Alarmlar: `SyntheticIsolationFailed` P1 (beklemesiz), `SyntheticCheckFailed` P2 (5 dk), `SyntheticStale` P3 (2 saat çalışmadı).
- Anahtar root'un okuduğu bir ortam dosyasında durur, hiçbir çıktıya yazılmaz; yapılandırma istekten önce doğrulanır. Yalnız HTTPS, sertifika doğrulanır, yönlendirme izlenmez.

## Alternatifler
- Dış izleme servisi (ör. barındırılan uptime aracı): anahtarı üçüncü tarafa vermek gerekir ve barındırma kararına bağlı; reddedildi. Sunucu çökerse `SyntheticStale` yerine `ApiDown` ve Prometheus'un kendi hedef alarmları uyarır.
- Kontrolü api içinde bir worker işi olarak yapmak: kenarı (Cloudflare, Caddy, başlıklar) sınamaz; reddedildi.
- İzolasyonu yalnız test paketiyle sınamak: dağıtılmış sistemdeki yapılandırma hatalarını görmez; test paketi kalır, sonda ek.

## Sonuçlar
- Sunucu kurulumuna bir adım eklenir: iki sentetik kurum, bir anahtar, ortam dosyası, zamanlayıcı (`docs/runbooks/sentetik-kontroller.md`).
- Sentetik kurumların küçük bir kullanımı olur; bütçeleri düşük tutulur.
- Sunucunun kendisinden yapılan kontrol, sunucunun tamamen erişilemez olduğu durumu göremez; bu, barındırma kararında dış bir canlılık kontrolüyle tamamlanır (OPEN-1).
