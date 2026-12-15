# Gömme betiği (`widget.js`)

- **Tarih:** 2026-12-15
- **Durum:** kabul edildi
- **İlgili:** Spec 05 §5.1, API-030, API-031, API-032, API-033, SEC-092, SEC-100, SEC-102, SEC-103; issue #98; karar kaydı 2026-12-15-barindirilan-sohbet-sayfasi

## Bağlam

Kurum, sohbeti kendi sitesine tek bir `<script>` etiketiyle ekliyor. Betik kurumun sayfasında, kurumun güvenlik politikasıyla çalışıyor. Sohbetin kendisi ise sohbet origin'indeki barındırılan sayfada (#97). Üç şey kararlaştırılmalıydı:
- ikisi arasındaki köprü;
- düğmenin görünüşü;
- betiğin bütünlüğü.

## Karar

### Paket ve bütünlük

- **Paket:** `widget/src/loader/`, bağımlılıksız TypeScript.
  - esbuild tek IIFE dosyası üretiyor; dosya `backend/app/static/loader/widget.js` olarak commit'leniyor.
  - CI yeniden üretip karşılaştırıyor. 10 KB gzip bütçesini aşan derleme kırmızı.
  - Bugün yaklaşık 3,2 KB gzip.
- **Sürümlü yol ve SRI:** dosya `https://<sohbet origin'i>/widget/v1/widget.js` adresinde.
  - Derleme sha384 özetini `manifest.json`'a yazıyor. Sunucu dosyayı ilk kullanımda bu özetle karşılaştırıyor; uyuşmazsa dosyayı hiç sunmuyor.
  - Snippet `integrity` ve `crossorigin="anonymous"` taşıyor. Bu yüzden yanıt `Access-Control-Allow-Origin: *` ve `Cross-Origin-Resource-Policy: cross-origin` ile dönüyor. Kimlik bilgisi yok, dosya herkese aynı.
- **Sürüm politikası:**
  - İlk kurum canlıya alındıktan sonra `v1` dosyası değişmez.
  - Değişen her yükleyici yeni bir yoldan (`v2`) çıkar; eski dosya yerinde kalır. Aksi halde kurumların sabitlediği `integrity` tutmaz ve tarayıcı betiği hiç çalıştırmaz. Bu bozulma güvenli tarafta kalır ama düğme kaybolur.
  - Canlıya alınmadan önceki değişiklikler `v1`'i günceller.

### Sayfadaki iz

- **Tek global:** betik yalnız `window.Justbot` tanımlıyor (`open()`, `close()`, `ask(text)`).
  - Nesne dondurulmuş; özellik yazılamaz ve silinemez.
  - Sayfada zaten bir `Justbot` varsa betik hiçbir şey yapmıyor.
  - Tema gelmeden yapılan çağrılar (en çok 10) sırayla sonra uygulanıyor.
  - Derlenmiş dosyanın sayfaya yalnız bu adı eklediği testte denetleniyor.
- **Düğme:** kapalı (closed) Shadow DOM içinde, kendi `<justbot-launcher>` öğesinde.
  - Stil, oluşturulabilir stil sayfasıyla (`adoptedStyleSheets`) veriliyor. Satır içi `<style>` yalnız bunu desteklemeyen eski tarayıcılarda devreye giriyor.
  - Renk ve konum CSSOM ile atanıyor.

### Tema ucu (API-033, spec'e eklendi)

`GET /widget/v1/config/{widget_id}` düğmenin rengini, yanını ve varsayılan dilini döndürüyor.
- Yalnız `Origin` başlığı widget'ın izinli sitelerinden biriyle birebir eşleşen isteğe cevap veriyor.
- Başka site, `Origin`'siz istek, kapalı widget ya da askıdaki kurum genel 404 alıyor; o sitede düğme hiç çizilmiyor.
- Yanıt `Access-Control-Allow-Origin: <o site>`, `Vary: Origin`, `Cache-Control: private, max-age=300` taşıyor; IP başına sınırlı.
- Döndürdüğü bilgi barındırılan sayfanın zaten gösterdiği renkten ibaret.

Neden ayrı uç: API'nin CORS'u yalnız sohbet origin'ine açık (SEC-102), yani kurum sayfasındaki betik `/v1/widget/config`'i okuyamıyor. Rengi snippet'e gömmek ise paneldeki her tema değişikliğinde kurumun kodu değiştirmesini gerektirirdi.

### iframe

- İlk tıklamada kuruluyor (API-032).
- `sandbox="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox"` (SEC-103). `allow-forms` ve `allow-top-navigation` yok.
- `referrerpolicy="strict-origin-when-cross-origin"`. Bu, #97'nin kabul ölçütü: Firefox'ta `ancestorOrigins` yok ve sayfa gömen origin'i referrer'dan okuyor. Öğenin politikası sitenin `no-referrer` politikasının önüne geçiyor.
- `title` ve boş `allow` taşıyor.
- Anahtar adresin parçasında (`#k=`): hiçbir istek ve referrer onu taşımıyor.
- Kapatınca iframe gizleniyor, silinmiyor; konuşma korunuyor.

### Köprü (SEC-103)

- Mesaj biçimi `{source: "justbot", v: 1, type, text?}`. Şema anahtar kümesine kadar birebir denetleniyor; düz nesne dışındaki her şey düşüyor.
- **Sayfa → yükleyici:** `ready`, `close`. Yükleyici yalnız kendi iframe'inin penceresinden (`event.source`) ve tam sohbet origin'inden geleni kabul ediyor. Gönderirken hedef origin sohbet origin'i.
- **Yükleyici → sayfa:** `init`, `ask`. Sayfa yalnız doğrudan ebeveyninden ve kendi hesapladığı gömen origin'den geleni kabul ediyor. Gönderirken hedef origin o. Gömen origin bilinmiyorsa (doğrudan açılış) köprü hiç kurulmuyor.
- Sayfa `init` gelene kadar kapat düğmesi göstermiyor ve `ask` kabul etmiyor.
- `ask` metni 1–1.000 karakter. Giriş kutusuna hiç dokunmuyor (ziyaretçinin taslağı kalıyor). Cevap sürerken ya da bot seçilmemişken gelen soru bekletiliyor ve sayfa boşalır boşalmaz (cevap bitince, bot seçilince) soruluyor; yalnız en son soru bekliyor.
- Cevap, soru geçmişi ya da token hiçbir yönde geçmiyor (API-031). Kurum sayfasından sohbet sayfasına giden tek kullanıcı metni, kurumun kendi `Justbot.ask(text)` çağrısı.

## Alternatifler

- **Renk ve konumu snippet özniteliklerinden okumak:** sunucu ucu gerektirmezdi. Ama her panel tema değişikliği her sitede elle güncelleme isterdi ve izinsiz sitede de düğme çizilirdi. Reddedildi.
- **İçerik özetli dosya adı (`widget.<hash>.js`):** her güncellemede snippet değişirdi. Spec'teki sürümlü yol + SRI biçimi korundu.
- **Açık (open) Shadow DOM:** kurum betiği düğmenin içine erişebilirdi. Kapalı kök hem stil hem erişim yalıtımı veriyor.
- **Gömen origin'i köprü mesajının `event.origin`'inden almak:** oturum ilk yüklemede açıldığı için mesaj gelene kadar beklemek gerekirdi. Referrer politikası yeterli; köprü yalnız etkileşim için.

## Sonuçlar

- Kurumun sitesi CSP kullanıyorsa `script-src`, `connect-src` ve `frame-src`'ye sohbet origin'ini eklemesi gerekiyor. Kılavuz: `docs/runbooks/widget-gomme.md`.
- Panel (M7) gömme kodunu `manifest.json`'daki `integrity` değeriyle üretecek.
- İlk canlıdan sonra yükleyicide yapılan her değişiklik `v2` demek.

## Ek inceleme 1 (code review, 1. tur; tarayıcı turu)

- **Çerçeve düğmenin köşesinde açılmıyordu.** `.jb-frame` yalnız `bottom` taşıyordu; tema `right` iken çerçeve sayfanın sol kenarında açılıyordu (tarayıcı turunda da görüldü). Çerçeve artık düğmeyle aynı köşe sınıfını (`jb-right`/`jb-left`) alıyor. Test: `loader.test.ts` "draws only a labelled button…".
- **Telefonda çerçeve düğmeyi örtüyordu.** ≤480 px'de çerçeve tüm ekranı kaplıyordu; sayfa köprüyü kuramazsa (hata sayfası, gömen origin bilinmiyor) kapat düğmesi de çıkmıyordu ve sohbetten çıkış kalmıyordu. Telefonda çerçeve artık düğmenin üstünde bitiyor; yükleyicinin kendi kapat düğmesi her durumda görünür. Test: "keeps the button uncovered on a phone…".
- **Telefonda çerçeve 150 px kalıyordu** (tarayıcı turunda görüldü). iframe yerine konan (replaced) bir öğe; `top` + `bottom` ve `height: auto` onu esnetmiyor, varsayılan 150 px'de bırakıyor. Yükseklik artık açıkça hesaplanıyor (`calc(100% - … - 68px)`).
- Düzeltmeler geri alındığında ilgili test kırılıyor (mutasyon kontrolü).
- **Tarayıcı turu** (başsız Chrome, CDP): sahte kurum sayfası sıkı CSP (`style-src 'none'`, satır içi izin yok) ve `Referrer-Policy: no-referrer` ile; snippet gerçek `integrity` değeriyle.
  - Betik yüklendi; sayfaya yalnız `Justbot` eklendi; düğmenin kökü kapalı; konsolda CSP ya da SRI hatası yok.
  - İlk tıklamada iframe açıldı: sandbox, `referrerpolicy`, anahtar yalnız parçada.
  - Köprü bağlandı, sayfada kapat düğmesi çıktı. `Justbot.ask` bot seçilmeden soruyu kutuya yazdı; bot seçilince soruyu gönderdi ve cevap geldi.
  - Sayfanın kapat düğmesi ve sohbet içindeki Esc çerçeveyi gizledi, odak düğmeye döndü; Enter ile yeniden açıldı.
  - Masaüstünde çerçeve düğmenin köşesinde; 390 px genişlikte ekranı düğmenin üstüne kadar dolduruyor.

## Ek inceleme 2 (code review, 2. tur)

- **Widget'ın varsayılan dili sayfayı ve tarayıcıyı eziyordu.** `data-lang` yokken yükleyici iframe'e her zaman `?lang=<widget varsayılanı>` geçiriyordu; barındırılan sayfa sorgudaki dili tarayıcı dilinden önce tuttuğu için İngilizce bir kurum sayfasındaki İngilizce tarayıcılı ziyaretçi sohbeti Türkçe görüyordu.
  - Sohbetin dili artık: `data-lang`, yoksa kurum sayfasının `lang`'ı. İkisi de yoksa `?lang=` hiç gönderilmiyor ve sayfa doğrudan açıldığındaki gibi tarayıcıyı, sonra widget varsayılanını izliyor.
  - Düğme metninin dili: aynı sıra, sonra tarayıcı, en son widget varsayılanı.
  - Test: "speaks the snippet's language, else the host page's…". Üç değişiklik de geri alındığında test kırılıyor.

## Ek inceleme 3 (code review, 3. tur)

- **Cevap akarken gelen `Justbot.ask` sorusu kayboluyordu.** Sayfa soruyu sessizce bırakıyordu; yükleyici ise kuruma `true` dönmüştü. Soru artık giriş kutusuna yazılıyor (bot seçilmemiş durumdaki gibi). Test: `app.test.ts` "asks the host's question…"; düzeltme geri alındığında kırılıyor.

## Ek inceleme 4 (code review, 4. tur)

- **3. turdaki düzeltme ziyaretçinin taslağını siliyordu.** Soruyu kutuya yazmak, ziyaretçinin o anda yazdığı metnin üstüne yazıyordu ve soru cevap bitince de gönderilmiyordu. Kurumun sorusu artık kutuya hiç yazılmıyor; bekletiliyor ve cevap bitince ya da asistan seçilince kendiliğinden soruluyor. Test: `app.test.ts` "asks the host's question, and keeps it waiting…"; bekletmeyi kaldırınca ve kutuya yazmaya dönünce test kırılıyor.
