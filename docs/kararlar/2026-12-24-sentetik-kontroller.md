# Saatlik sentetik kontroller (OPS-033)

## Bağlam
OPS-033 saatlik üç kontrol ister: uçtan uca sohbet, kiracı izolasyonu sondası, güvenlik başlıkları. Spec 07 §5.4'te izolasyon sondasının başarısızlığı P1. `2026-12-21-zamanlanmis-isler.md` bunu "dış izleme gerekir, barındırma kararıyla (OPEN-1)" diye açık bırakmıştı. Barındırma kararı ertelendi, ama kontrolün kendisi barındırmadan bağımsız yazılabilir.

## Karar
- Sunucuda (yedekleme gibi) bir systemd zamanlayıcısı `deploy/synthetic/probe.py`'yi saatte bir çalıştırır. Betik yalnız standart kütüphane kullanır ve **kenardan** (Cloudflare → Caddy → api) geçer, yani ziyaretçinin yolunu sınar. Sonuçlar node-exporter textfile'ına, alarmlar Prometheus'a gider.
- İki sentetik kurum: A'nın yalnız `chat` kapsamlı anahtarı kendi botuna sabit bir soru sorar (önbellek sayesinde ilk sorudan sonra LLM maliyeti yok, yalnız bir embedding), sonra B'nin botuna sorar. **Cevap (2xx) sızıntıdır** (P1). 404 izolasyonu kanıtlar; başka her durum (401, 429, 5xx, cevapsızlık) hiçbir şey kanıtlamaz ve ayrı bir P2 kontrolü (`isolation_reach`) olur: kesinti ya da anahtar döndürme P1 çaldırmaz. B'nin anahtarı verilirse B'nin botunun hâlâ cevap verdiği de doğrulanır.
- Başlık kontrolü: HSTS, `nosniff`, CSP'de `frame-ancestors` (API'de ayrıca `default-src 'none'`), Referrer-Policy; sürüm söyleyen `Server` ya da `X-Powered-By` yok.
- Alarmlar: `SyntheticIsolationFailed` P1 (beklemesiz), `SyntheticCheckFailed` P2 (5 dk), `SyntheticStale` P3 (2 saat çalışmadı).
- Anahtar root'un okuduğu bir ortam dosyasında durur, hiçbir çıktıya yazılmaz; yapılandırma istekten önce doğrulanır. Yalnız HTTPS, sertifika doğrulanır, yönlendirme izlenmez.

## Alternatifler
- Dış izleme servisi (ör. barındırılan uptime aracı): anahtarı üçüncü tarafa vermek gerekir ve barındırma kararına bağlı; reddedildi. Sunucu çökerse `SyntheticStale` yerine `ApiDown` ve Prometheus'un kendi hedef alarmları uyarır.
- Kontrolü api içinde bir worker işi olarak yapmak: kenarı (Cloudflare, Caddy, başlıklar) sınamaz; reddedildi.
- İzolasyonu yalnız test paketiyle sınamak: dağıtılmış sistemdeki yapılandırma hatalarını görmez; test paketi kalır, sonda ek.

## Sonuçlar
- Sunucu kurulumuna bir adım eklenir: iki sentetik kurum, bir anahtar, ortam dosyası, zamanlayıcı (`docs/runbooks/sentetik-kontroller.md`).
- Sentetik trafik gerçek trafik gibi kaydedilir: A'nın raporları ve kullanımı, platform metrikleri (istek, gecikme, önbellek) saatte bir sohbet içerir; bütçeleri düşük tutulur.
- Sunucunun kendisinden yapılan kontrol, sunucunun tamamen erişilemez olduğu durumu göremez; bu, barındırma kararında dış bir canlılık kontrolüyle tamamlanır (OPEN-1).

## Ek inceleme 1: 6 bulgu, düzeltildi

- İzolasyon P1'i sızıntı olmadan da çalabilirdi (401 döndürülmüş anahtar, 429, 5xx, ağ hatası) → yalnız cevap sızıntı; diğerleri `isolation_reach` (P2).
- `OSError` dışındaki hatalar betiği düşürüp eski "hepsi iyi" dosyasını bırakıyordu → her kontrol her hatayı yakalar, dosya her koşuda yazılır.
- Sabit son kullanıcı soru hakkını doldurabilirdi → saatle değişir.
- Sentetik trafiğin rapor ve metriklere girdiği yazıldı.
- systemd birimi: dizin yoksa düşmez (`-`), sıkılaştırma eklendi.
- B'nin botu yayından kalkarsa 404 sonsuza dek geçerdi → isteğe bağlı B anahtarıyla doğrulama.

## Ek inceleme 2: kod temiz; kılavuzda 3 not, düzeltildi

- Ortam dosyası örneğinde satır sonu yorumu değere karışırdı → yorum ayrı satırda; betik boşluklu ya da ASCII dışı anahtarı reddeder.
- Metrik dizininin root'a ait olması gerektiği yazıldı (birim yetki aşamaz).
- B'nin belgesine de aynı sorunun cevabı konur: B'nin kendi sorusu da önbellekten gelir.

## Ek inceleme 3: temiz

- Bir ifade düzeltmesi uygulandı (kurulum 1. adım B'nin belgesini de anar).
