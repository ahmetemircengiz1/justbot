# Barındırılan sohbet sayfası (`/w/{widget_id}`)

- **Tarih:** 2026-12-15
- **Durum:** kabul edildi
- **İlgili:** Spec 05 §5.2–5.3, API-040, API-050, API-052, API-061, SEC-024, SEC-026, SEC-064, SEC-100, SEC-101, RAG-140; issue #97

## Bağlam

Sohbet arayüzü kurumun sitesinde değil, platformun sohbet origin'indeki bir sayfada çalışıyor (`/w/{widget_id}`). Bu sayfa iki yoldan açılıyor:
- gömme betiğinin (#98) açtığı iframe;
- doğrudan bağlantı (QR, mobil WebView).

Sayfa dört şeyi yapmak zorunda:
1. bot cevabını XSS'e kapalı biçimde göstermek (SEC-024, SEC-026);
2. yalnız widget'ın izinli sitelerinde çerçevelenmek (SEC-100);
3. 60 KB gzip bütçesine sığmak (API-040);
4. WCAG 2.1 AA'yı karşılamak (API-050).

## Karar

- **Paket:** `widget/` altında bağımlılıksız, saf TypeScript.
  - esbuild tek IIFE dosyası ve CSS üretiyor; ad içerik özetiyle (`app.<16 hex>.js/css`) veriliyor.
  - Çıktı `backend/app/static/chat`'e yazılıp commit'leniyor. Backend imajı Node gerektirmiyor.
  - CI çıktıyı kilitli bağımlılıklarla yeniden üretip commit'lenenle karşılaştırıyor; fark varsa kırmızı. Sunulan dosya her zaman kaynağın derlenmiş hali.
  - Bugünkü boyut 11,8 KB gzip (bütçe 60 KB). Testte de denetleniyor.
- **Cevabın gösterimi (SEC-026 değişti):** DOMPurify yerine kendi Markdown alt kümesi okuyucumuz (`lib/safeHtml.ts`) kullanılıyor.
  - Sunucu (`guard/sanitizer.py`) cevabı yalnız izinli Markdown olarak gönderiyor; diğer tüm işaretler ters bölüyle kaçışlı geliyor.
  - İstemci bu dilbilgisini okuyup düğümleri `createElement` / `textContent` ile kuruyor. Hiçbir aşamada HTML dizesi ayrıştırılmıyor.
  - Cevaptaki `<img onerror=…>` gibi her işaret ekranda metin olarak görünüyor. Bu, "HTML'i ayrıştırıp temizlemek"ten daha dar bir yüzey ve 20 KB'lık bir bağımlılığı da gereksiz kılıyor.
  - Bağlantı yalnız `[metin](https://…)` biçiminden kuruluyor; kimlik bilgisi ve port taşıyan adresler reddediliyor. Çıplak adres bağlantıya dönmüyor (otomatik bağlantı yok).
  - `[S1]`, `[S1, S3]` ve `[S1-S3]` biçimindeki atıflar bu cevabın kaynaklarıyla eşleşirse etiketli rozete dönüşüyor. Bilinmeyen kimlik ve `[TELEFON]` gibi maskeler metin olarak kalıyor.
  - Ret kartı, kaynak kartı ve atıf ayrıntısı yalnız `textContent` ile yazılıyor.
  - Özellikler fast-check ile sınanıyor: yalnız izinli öğeler üretiliyor, bağlantı dışında öznitelik yok, düz metin kaybolmuyor.
- **Sayfa yanıtı ve CSP (SEC-100 değişti):** widget başına üretiliyor.
  - `frame-ancestors` yalnız widget'ın `allowed_origins` listesinden geliyor. Liste boşsa `'none'`. Biçimi bozuk bir değer CSP'ye hiç girmiyor, böylece saklı bir değer yeni yönerge ekleyemiyor.
  - `connect-src` yalnız API origin'i.
  - Spec'teki politikaya tek ek Turnstile (`script-src` ve `frame-src` için `https://challenges.cloudflare.com`). İnsan doğrulaması (SEC-064) sayfanın içinde çözülmek zorunda; Cloudflare betiği başka bir yerden yüklenemiyor.
  - Satır içi script ve stil yok. API origin'i bir `<meta>` etiketinde HTML-kaçışlı olarak geliyor.
  - Bu yolda ara katmanın `X-Frame-Options: DENY` başlığı eklenmiyor; o başlık her iframe'i kırardı ve yerine geçen `frame-ancestors` daha dar. Diğer tüm yanıtlar DENY almaya devam ediyor (testli).
  - Bilinmeyen veya kapalı widget 404 alıyor. Sayfa isteği IP başına sınırlanıyor.
- **Anahtar URL parçasında:** `pk_` anahtarı sorgu dizesinde değil `#k=` parçasında taşınıyor. Parça hiçbir isteğe eklenmiyor; böylece anahtar sunucu ve vekil loglarına, `Referer`'a girmiyor. Anahtar zaten yayımlanabilir; bu yalnız gürültüyü azaltıyor.
- **Oturum:**
  - Özne kimliği 16 rastgele baytın base64url hali; sayfanın kendi (bölümlenmiş) yerel deposunda widget başına tutuluyor. Depo engelliyse sayfa ömrü boyunca bellekte kalıyor.
  - Token bitmeden bir dakika önce sessizce yenileniyor. Zincir bittiyse (401) yeni oturum Turnstile ile açılıyor.
  - Gömen origin önce `location.ancestorOrigins`, yoksa `document.referrer`'dan okunuyor. Sunucu bu değeri ayrıca izin listesine karşı denetliyor; istemcinin söylediğine güvenilmiyor.
- **Arayüz (Spec 05 §5.3):**
  - Bot seçimi kartlarla yapılıyor. Enter gönderiyor, Shift+Enter yeni satır açıyor. 900 karakterden sonra sayaç beliriyor.
  - Yazılırken "Durdur" düğmesi isteği iptal ediyor.
  - Hak 3 veya altına inince kalan soru gösteriliyor; hak bitince giriş kilitleniyor ve yenilenme saati yazıyor.
  - Bozulma modunda kaynak önerileri gösteriliyor. `pii_masked` bildirimi sayfa başına bir kez çıkıyor.
  - 👎 ile neden ve kısa yorum gönderiliyor.
  - Dil TR/EN arasında konuşma kaybolmadan değişiyor.
  - Akış `aria-live="polite"` ile duyuruluyor. Atıf paneli odak tuzağı kuruyor ve Esc ile kapanıyor. `prefers-reduced-motion` destekleniyor.
- **Konuşmayı silme onayı:** ikinci bir "Silmeyi onayla" düğmesiyle isteniyor; tarayıcı iletişim kutusu kullanılmıyor (API-061). Kural "yıkıcı işlemde adı yazarak onay" diyor, ancak bu kural panel varlıkları için (kurum, bot, kaynak). Konuşmanın adı yok ve kişi yalnız kendi konuşmasını siliyor; iki adımlı onay yeterli.
- **Dağıtım notu:** sohbet origin'i (`PUBLIC_CHAT_ORIGIN`) vekilde yalnız `/w/` yollarına yönlenmeli. Vekil yapılandırması dağıtım işinde yapılacak.

## Alternatifler

- **DOMPurify + bir Markdown kütüphanesi:** iki bağımlılık ve ~30 KB gzip ekler. HTML ayrıştırma yüzeyi kalır ve kütüphanelerin otomatik bağlantı, ham HTML gibi varsayılanlarını tek tek kapatmak gerekir. Reddedildi.
- **Preact/React:** bütçeye sığar ama bu boyutta bir sayfa için gereksiz. Panel (M7) React kullanacak; widget bağımsız kalıyor.
- **Derlemeyi imaj içinde yapmak (çok aşamalı Dockerfile):** imaj derlemesine Node ve npm ağı ekler; CI'daki "aynı mı" karşılaştırması aynı güvenceyi daha ucuza veriyor. Reddedildi.
- **Turnstile'ı ayrı bir sayfada çözüp token'ı postMessage ile geçirmek:** CSP'yi `'self'`'e indirir ama yeni bir mesaj yüzeyi açar ve SEC-103 doğrulamasını iki yöne taşır. Reddedildi.

## Sonuçlar

- Widget değişikliği yapan her PR derlemeyi de commit'lemek zorunda; CI unutulanı yakalıyor.
- jsdom renk hesaplayamadığı için kontrast axe testinde kapalı. Kontrast CSS değişkenleriyle sağlanıyor: kurum rengi API-051 ile 4,5:1'in altında kabul edilmiyor, geri kalanı sabit AA renkleri. Elle klavye turu PR'da raporlanıyor.
- SEC-026 ve SEC-100 spec'te bu karara göre güncellendi; ilgili kural ve denetim listesi metinleri de.
