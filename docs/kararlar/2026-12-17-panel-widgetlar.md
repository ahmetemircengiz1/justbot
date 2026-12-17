# Panelde widget'lar ve gömme kodu (#110)

- **Tarih:** 2026-12-17
- **Durum:** Kabul
- **İlgili:** Spec 05 §5.1, §6.1; API-030…033, API-051, API-060, API-061, API-070; SEC-045, SEC-090, SEC-092

## Bağlam
M7'nin widget ekranı. Widget uçları (#93) var, ama üç şey eksikti:
- Panelin gömme kodunu kurabileceği bir kaynak: yayımlanmış yükleyici sürümü ve onun `integrity` değeri.
- Anahtar döndürmede yeniden doğrulama: issue bunu istiyor; uç yalnız Editor rolü arıyordu.
- Doğrudan bağlantının QR kodu.

## Karar
1. **Gömme bilgisi ucu:** `GET …/widgets/{wdg}/embed` (Owner, Editor).
   - **Yükleyici:** `manifest.json`'da `released: true` olan en yeni `widget.js` sürümünü, adresini (`PUBLIC_CHAT_ORIGIN/widget/<v>/widget.js`) ve `integrity` değerini veriyor. Sabitlenmiş sürüm yoksa `loader: null` dönüyor; panel kod üretmiyor, nedenini yazıyor. Bir kurumun sayfasındaki kod sürümü ve özetiyle sonsuza dek sabit kalıyor; değişebilecek bir dosya koda girmemeli (2026-12-15-widget-yukleyici).
   - **Doğrudan bağlantı:** barındırılan sayfanın adresi yalnız "doğrudan erişim" açıkken dönüyor (SEC-092 katman 3).
   - **Anahtar:** uçta anahtar yok; yalnız önek saklanıyor. Düz anahtar yalnız oluşturma ya da döndürme cevabında bir kez görünüyor. Panel onu yalnız bellekte tutuyor, widget sayfası bir kez gösterip unutuyor. Sonraki ziyaretlerde kod önekle (`pk_live_AbCd…`) gösteriliyor, yanında "anahtarınızı yazın ya da döndürün" notu var.
2. **Döndürme yeniden doğrulamalı:** `rotate-key` artık Owner/Editor + son 10 dk TOTP (`EditorRecentMfa`) istiyor. Döndürme eski anahtarı hemen durdurduğu için sitedeki widget'ı kapatabilen hassas bir işlem. Panelde önce bir onay adımı var (tarayıcı iletişim kutusu yok), ardından gerekirse TOTP penceresi açılıyor.
3. **QR kodu panelde üretiliyor:** `qrcode-generator@2.0.4`.
   - **Kütüphane:** MIT lisanslı, bağımlılıksız, tam sürümle sabit.
   - **Çizim:** modüller React'in kurduğu tek bir SVG `path` olarak çiziliyor. HTML dizesi ya da dışarıdan görsel yok, CSP değişmiyor. Hata düzeltme seviyesi M.
   - **Maliyet:** paket yaklaşık 15 KB gzip büyüdü (128,8 → 143,9 KB; bütçe 200 KB).
4. **Ekranlar:**
   - **Liste:** ad, durum, bot sayısı, anahtar öneki. Editörler ada göre yeni widget oluşturabiliyor.
   - **Ayrıntı:**
     - izinli siteler (satır başına bir site, yolsuz; panel aynı sitenin iki kez yazılmasını reddediyor), sıralı bot seçimi (yukarı/aşağı/çıkar);
     - tema: renk, beyaz yazıyla karşıtlık oranı ve canlı önizleme, konum, varsayılan dil;
     - soru hakkı ve süresi, aydınlatma bağlantısı (https), doğrudan erişim, durum, salt okunur insan doğrulaması modu;
     - gömme kodu, doğrudan bağlantı ve QR, anahtar döndürme, adı yazarak silme.
   - **Viewer:** ayarları salt okunur görüyor; gömme kodu, döndürme ve silme gösterilmiyor. Sunucu yine her çağrıda karar veriyor.

## Alternatifler
- **QR'ı sunucuda üretmek (Python `segno`):** bağımlılık imaja ve kilit dosyasına girer, ağsız derleme zinciri değişir. Tarayıcıda SVG daha az hareketli parça demek.
- **QR kodlayıcıyı elle yazmak:** Reed-Solomon ve maske seçimi hataya açık; doğrulayacak bir kod çözücü de yok.
- **Kodu sabitlenmemiş sürümle de üretmek:** sabitlenmemiş dosya değişince `integrity` uyuşmaz, kurumun sitesindeki düğme sessizce kaybolur. Reddedildi.
- **Düz anahtarı saklayıp yeniden göstermek:** SEC-090'a aykırı.

## Sonuçlar
- Kurumlar gömme kodunu ancak bir yükleyici sürümü sabitlendikten sonra alabiliyor: ilk canlı kurumdan önce `widget/loader-release.json` içinde `v1` sabitlenmeli (açık iş).
- `rotate-key` için 10 dk'dan eski oturum `step_up_required` alıyor; panel bunu kendisi karşılıyor.
- Otomatik yönlendirme (M9) bu ekranda yok.

## Ek inceleme 1 (code review medium, 4 bulgu)
1. **Döndürme taslağı siliyordu:** ayar formu `updated_at`'e bağlıydı; döndürme de `updated_at`'i değiştirdiği için kaydedilmemiş ayarlar sessizce kayboluyordu. Form artık yalnız düzenlediği alanlar sunucuda değişince yeniden kuruluyor. Test: siteler düzenlenip anahtar döndürülünce taslak duruyor.
2. **Sunucunun reddettiği siteler:** panel her `http:` adresini ve IPv6'yı kabul ediyor, sunucu genel bir 400 dönüyordu, hangi satırın yanlış olduğu görünmüyordu. `siteOrigin` artık `canonical_origin` kurallarına uyuyor: https; http yalnız localhost ve 127.0.0.1 için; IPv6 yok; en çok 255 karakter. ASCII olmayan host da reddediliyor, çünkü tarayıcı onu punycode'a çeviriyor ve satırla eşleşmiyor. Test: üç kötü örnek alanda hata veriyor, localhost kabul ediliyor; property testi sunucu kuralını izliyor.
3. **"Silinmiş bot" yanlış alarmı:** botlar yüklenirken ya da okunamadığında seçili her bot "Silinmiş bot" görünüyordu. Artık yükleniyor ya da kimliğiyle gösteriliyor, hata da yazılıyor. Kurum başına en çok 50 bot var (2026-12-10-bot-yonetimi), tek sayfa (100) yeterli.
4. **Sayı yazım hatası sınırı siliyordu:** `type="number"` alanında ayrıştırılamayan metin boş değer veriyordu, panel `null` gönderip soru hakkını platform varsayılanına çeviriyordu. Alanlar artık metin (`inputMode="numeric"`); rakam dışı bir değer "aralık dışında" hatası veriyor, yalnız gerçekten boş alan varsayılan demek. Test: `50a` gönderilmiyor; boşaltılan alan `null` gidiyor.
- **Mutasyon:** 7 mutantın 6'sı öldü. Hayatta kalan ASCII denetimiydi ve gereksiz çıktı, kaldırıldı; yerine uzunluk sınırı geldi, onun mutantı da öldü.

## Ek inceleme 2 (code review medium, 1 bulgu)
- **Soru hakkı sınırları:** panel 1–1000 soru ve 1–168 saati kabul edip ipucunda da öyle yazıyordu. Sunucu ise platform ayarlarındaki sınırlara bakıyor (`QUESTION_ALLOWANCE_MAX` varsayılan 50, `QUESTION_WINDOW_HOURS_MAX` 24). Sınırın üstünde bir değer alan belirtmeyen genel bir 400 alıyordu. Widget cevabındaki `usage_limit` artık `max_question_allowance` ve `max_question_window_hours` taşıyor; değerler servisin `WidgetRules`'undan geliyor. Panel ipucunu ve alan denetimini bunlarla yapıyor. Test: backend'de sınır düşürülünce cevap yeni sınırı gösteriyor; panelde 51 ve 48 alanda hata veriyor, 50 ve 24 gidiyor. Mutasyon: iki taraftaki sabit sınır mutantı da öldü.

## Ek inceleme 3 (code review medium, 1 bulgu)
- **Düşürülen sınır kaydı kilitliyordu:** platform üst sınırı düşürülünce, kayıtlı değeri sınırın üstünde kalan widget'ta hiçbir değişiklik kaydedilemiyordu; yalnız ad değişikliği bile. Form iki soru hakkı alanını da her seferinde gönderip yeni sınırla denetliyordu. Sunucu ise sınırın üstündeki kayıtlı değeri yalnız alan gönderilmediğinde kırpıyor. Panel artık bir sınır alanını yalnız düzenlendiyse denetleyip gönderiyor; dokunulmayan alan gövdeye girmiyor. Test: kayıtlı 50, sınır 30 iken ad değişikliği `usage_limit`'siz gidiyor; yalnız süre düzenlenince yalnız süre gidiyor. Mutasyon: iki mutant da öldü.

## Ek inceleme 4 (code review medium, 1 bulgu)
- **Türkçe karakterli aydınlatma bağlantısı:** panel `https://www.uni.edu.tr/kişisel-verilerin-korunması` gibi bir adresi kabul ediyordu, sunucu ASCII olmayan karakter yüzünden genel bir 400 dönüyordu. Panel adresi artık tarayıcının kodlanmış biçimiyle (`URL.href`: yolu yüzde kodlu, host punycode) gönderiyor; 500 karakter sınırı bu biçime uygulanıyor. Test: Türkçe host ve yol ASCII olarak gidiyor; property testi her https adresin yazdırılabilir ASCII ve en çok 500 karakter gittiğini gösteriyor. Mutasyon: kodlama çıkarılınca iki test de kırılıyor.

## Ek inceleme 5 (code review medium, 2 bulgu)
1. **Anahtarsız kopyalanan kod çalışmıyordu:** anahtar elde değilken, yani sonraki her ziyarette, kod `data-key="pk_live_AbCd…"` ile kopyalanabiliyordu. Bu kodla sitede her istek reddedilirdi. Anahtar yoksa kodda artık açık bir yer tutucu var (`ANAHTARINIZ` / `YOUR_KEY`), kopyalama düğmesi yok ve uyarı belirgin. Kopyalama yalnız anahtar bu ziyarette oluşturulmuş ya da döndürülmüşse var. Test: yer tutucu var, düğme yok; döndürünce düğme anahtarlı kodu kopyalıyor.
2. **Başka üyenin değişikliği eziliyordu:** kaydetme, dokunulmamış alanlar dahil formun hepsini gönderiyordu. Sayfası yenilenmemiş bir editör yalnız rengi değiştirse bile başka üyenin eklediği siteleri ve botları eski hâline döndürebiliyordu. Artık yalnız değişen alanlar gidiyor; tema anahtarları da ayrı ayrı. Sunucu temayı ve soru hakkını anahtar anahtar birleştiriyor. Aynı alanı iki kişi değiştirirse son yazan kazanır (bilinçli; sürüm ön koşulu ayrı bir iş). Test: yalnız renk değişince gövde `{theme: {primary_color}}`. Mutasyon: siteler, botlar ve konum mutantları öldü.
