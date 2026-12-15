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
- **Sürüm politikası (Ek inceleme 5 ile zorlanıyor):**
  - Her sürüm kendi klasöründe: `static/loader/<sürüm>/widget.js`; manifest her sürümün özetini tutuyor ve sunucu hepsini `/widget/<sürüm>/widget.js`'ten veriyor.
  - `widget/loader-release.json` derlenen sürümü (`current`) ve yayımlanmış her sürümün özetini (`released`) tutuyor. Yayımlanmış bir sürümün dosyası değişmez: değiştirecek bir derleme `build.mjs`'te hata veriyor, backend testi de manifest ve dosyanın sabitlenen özetle aynı kaldığını denetliyor. Değişiklik yeni bir sürüm (`v2`) olarak çıkıyor; eski sürümün klasörü ve manifest kaydı yerinde kalıyor.
  - İlk kurum canlıya alınırken `v1`'in özeti `released`'a yazılıyor. O güne kadar `v1` güncellenebiliyor.
  - Bu adım unutulamaz: derleme her sürüm için manifeste `released` yazıyor ve üretim ortamı (`JUSTBOT_ENV=prod`) sabitlenmemiş bir sürümle açılmayı reddediyor.

### Sayfadaki iz

- **Tek global:** betik yalnız `window.Justbot` tanımlıyor (`open()`, `close()`, `ask(text)`).
  - Nesne dondurulmuş; özellik yazılamaz ve silinemez.
  - Sayfada zaten gerçek (own) bir `Justbot` globali varsa betik hiçbir şey yapmıyor. `id="Justbot"` taşıyan bir öğe (adla erişim) betiği durdurmuyor; tanımlanan özellik onu gölgeliyor.
  - Tema gelmeden yapılan çağrılar (en çok 10) sırayla sonra uygulanıyor.
  - Derlenmiş dosyanın sayfaya yalnız bu adı eklediği testte denetleniyor.
- **Düğme:** kapalı (closed) Shadow DOM içinde, kendi `<justbot-launcher>` öğesinde. Öğe `<body>`'ye değil `<html>`'e ekleniyor: gezinmede `<body>`'yi değiştiren siteler (Turbo, pjax) düğmeyi silmiyor. Betik aynı sayfada yeniden çalışırsa ilk çalıştırmaya devrediyor: silinmiş düğmeyi geri koyuyor ya da tema alınamamışsa yeniden deniyor.
  - Stil, oluşturulabilir stil sayfasıyla (`adoptedStyleSheets`) veriliyor. Satır içi `<style>` yalnız bunu desteklemeyen eski tarayıcılarda devreye giriyor.
  - Renk ve konum CSSOM ile atanıyor.

### Tema ucu (API-033, spec'e eklendi)

`GET /widget/v1/config/{widget_id}` düğmenin rengini, yanını ve varsayılan dilini döndürüyor.
- Yalnız `Origin` başlığı widget'ın izinli sitelerinden biriyle birebir eşleşen isteğe cevap veriyor.
- Başka site, `Origin`'siz istek, kapalı widget ya da askıdaki kurum genel 404 alıyor; o sitede düğme hiç çizilmiyor. Bu 404 (ve 429/503) biçimi düzgün bir `Origin`'e CORS başlığıyla dönüyor, yani betik tarafından okunabiliyor; hiçbir widget'ı adlandırmıyor, veri taşımıyor.
- Yanıt `Access-Control-Allow-Origin: <o site>`, `Vary: Origin`, `Cache-Control: private, max-age=300` taşıyor.
- IP başına kendi sınırı var (`widget_theme_ip_limit_per_minute`, varsayılan 6.000/dk): uç her sayfa görüntülemesinde çağrılıyor. Sınır aşılınca 429 (ve 503) CORS başlığıyla dönüyor; betik "meşgul"ü "izinsiz"den ayırıp düğmeyi varsayılan görünümle çiziyor. İzinsiz sitede iframe yine `frame-ancestors` ile reddediliyor.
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
- **Sayfa → yükleyici:** `ready`, `close`, `taken` (metniyle: o `ask` sayfaya ulaştı; yükleyici soruyu kendi metnini taşıyan `taken` gelene kadar tutuyor ve her `ready`'de yeniden gönderiyor). Yükleyici yalnız kendi iframe'inin penceresinden (`event.source`) ve tam sohbet origin'inden geleni kabul ediyor. Gönderirken hedef origin sohbet origin'i.
- **Yükleyici → sayfa:** `init`, `ask`. Sayfa yalnız doğrudan ebeveyninden ve kendi hesapladığı gömen origin'den geleni kabul ediyor. Gönderirken hedef origin o. Gömen origin bilinmiyorsa (doğrudan açılış) köprü hiç kurulmuyor.
- Sayfa `init` gelene kadar kapat düğmesi göstermiyor ve `ask` kabul etmiyor. `taken` soru gerçekten sorulduğunda gidiyor; beklemeye alınan soru için gitmiyor.
- `ask` metni 1–1.000 karakter. Giriş kutusuna hiç dokunmuyor (ziyaretçinin taslağı kalıyor). Cevap sürerken ya da bot seçilmemişken gelen soru bekletiliyor ve sayfa boşalır boşalmaz (cevap bitince, bot seçilince) soruluyor; yalnız en son soru bekliyor.
- Cevap, soru geçmişi ya da token hiçbir yönde geçmiyor (API-031). Kurum sayfasından sohbet sayfasına giden tek kullanıcı metni, kurumun kendi `Justbot.ask(text)` çağrısı.

## Alternatifler

- **Renk ve konumu snippet özniteliklerinden okumak:** sunucu ucu gerektirmezdi. Ama her panel tema değişikliği her sitede elle güncelleme isterdi ve izinsiz sitede de düğme çizilirdi. Reddedildi.
- **İçerik özetli dosya adı (`widget.<hash>.js`):** her güncellemede snippet değişirdi. Spec'teki sürümlü yol + SRI biçimi korundu.
- **Açık (open) Shadow DOM:** kurum betiği düğmenin içine erişebilirdi. Kapalı kök hem stil hem erişim yalıtımı veriyor.
- **Gömen origin'i köprü mesajının `event.origin`'inden almak:** oturum ilk yüklemede açıldığı için mesaj gelene kadar beklemek gerekirdi. Referrer politikası yeterli; köprü yalnız etkileşim için.

## Sonuçlar

- Kurumun sitesi CSP kullanıyorsa `script-src`, `connect-src` ve `frame-src`'ye sohbet origin'ini eklemesi gerekiyor. Kılavuz: `docs/runbooks/widget-gomme.md`.
- Panel (M7) gömme kodunu `manifest.json`'daki ilgili sürümün `integrity` değeriyle üretecek.
- İlk canlıdan sonra yükleyicide (ve ortak `bridge/protocol.ts`'te) yapılan her değişiklik yeni sürüm demek; derleme buna zorluyor.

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

## Ek inceleme 5 (code review, 5. tur)

- **Sürüm dondurma yalnız yazılıydı.** Yükleyicideki ya da ortak protokoldeki bir değişiklik `v1`'i sessizce yeniden üretip CI'dan geçebilirdi; canlıda her kurumun `integrity`'si tutmaz, düğme her sitede kaybolurdu. Artık sürümler ayrı klasörlerde, yayımlanmış sürümün özeti `widget/loader-release.json`'da sabit; farklı bir derleme hata veriyor (yanlış özetle denendi: derleme 1 ile çıktı; doğru özetle 0). Backend testi "a released version never changes or disappears".
- **Tema ucu yoğun kampüste düğmeyi kaybettiriyordu.** Her sayfa görüntülemesi ortak 1.200/dk sınırına sayılıyordu ve 429'da düğme hiç çizilmiyordu. Ucun kendi, daha geniş sınırı var; 429/503 CORS başlığıyla okunabiliyor ve betik varsayılan görünümle düğmeyi çiziyor. Testler: `loader.test.ts` "draws the default button when the chat origin is busy…", `test_widget_loader.py` "…ip_limited_and_says_so_readably". Geri dönüş, okunabilir başlık, ayrı sınır ve başlığın yalnız biçimi düzgün origin'e verilmesi tek tek geri alınınca testler kırılıyor.

## Ek inceleme 6 (code review, 6. tur)

- **iframe yeniden yüklenince `Justbot.ask` kayboluyordu.** Yükleyici sayfayı ilk `ready`'den sonra hep hazır sayıyordu; yeniden yüklenen sayfa dinleyicisini kurmadan gönderilen soru düşüyordu. Sayfa artık aldığı her soruya `taken` diyor; yükleyici soruyu o gelene kadar tutuyor ve yeni `ready`'de yeniden gönderiyor. Test: `loader.test.ts` "keeps a question until the page takes it…"; onayı kaldırmak, soruyu gönderir göndermez silmek, sayfanın onayı ve şemadaki `taken` tek tek geri alınınca testler kırılıyor.

## Ek inceleme 7 (code review, 7. tur)

- **Kurumun sorusu taslakla aynıysa taslak siliniyordu.** Sayfa bir sorunun kutudan gelip gelmediğini metni kutudakiyle karşılaştırarak anlıyordu; ziyaretçinin gönderilmemiş taslağıyla aynı `Justbot.ask` metni kutuyu boşaltıyor, cevap başarısızsa kurumun sorusunu kutuya "geri" yazıyordu. Sorunun kaynağı artık açık bir bayrakla geliyor: gönder düğmesi ve Enter kutudan, örnek soru ve kurumun sorusu değil. Test: `app.test.ts` "asks the host's question…" (aynı metin durumu). Kurumun sorusunu kutudan gelmiş saymak testi kırıyor; karşılaştırmayı bayrağa ek koşul olarak geri getiren mutant eşdeğer (kutudan gelen yol her zaman kutunun kendi metnini gönderiyor).

## Ek inceleme 8 (code review, 9. tur; 8. tur temizdi, property testi için yapılan refaktörden sonra yeniden koşuldu)

- **`id="Justbot"` taşıyan bir öğe düğmeyi engelliyordu.** Tarayıcılar böyle bir öğeyi `window.Justbot` olarak gösteriyor; `"Justbot" in window` doğru dönüp betiği durduruyordu. Artık yalnız gerçek bir global özellik betiği durduruyor. Test: "is not kept away by an element named Justbot".
- **Geç gelen `taken` sonraki soruyu silebiliyordu.** Onay hangi soruya ait olduğunu söylemiyordu. `taken` artık metni taşıyor ve yalnız aynı metinli bekleyen soruyu siliyor. Test: "keeps a question until the page takes it…" (geç onay bölümü).
- Üç düzeltme de geri alındığında ilgili test kırılıyor.
- Not: 1. push'un pre-push doğrulaması dört rota denetimi testinde kırmızı çıktı. Neden doğrulama sürerken `widget_loader.py`'nin düzenlenmesiydi (`inspect.getsource` diskteki yeni dosyayı bellekteki eski satır numaralarıyla okudu); kod hatası değil. Push yeniden koşuldu.

## Ek inceleme 9 (code review, 10. tur)

- **`v1` sabitlenmemişti.** Canlıya alınmış kurum olmadığı için bu bilinçli bir karardı (yukarıdaki sürüm politikası), ama yalnız yazıyla korunuyordu. Artık derleme her sürüm için manifeste `released` yazıyor ve üretim ortamı sabitlenmemiş bir sürümle başlamıyor; ilk canlı kurulum sabitlemeyi zorunlu kılıyor. Testler: `test_app_factory.py` "…refuses an unreleased widget loader in prod" (yalnız üretimde denetlendiği de), `test_widget_loader.py` "production refuses an unreleased loader". `main.py`'deki çağrı kaldırılınca test kırılıyor.
- **Sayfa beklemeye aldığı soru için de `taken` diyordu.** Asistan seçilmemişken ya da cevap sürerken bekletilen soru onaylanmış sayılıyor, sayfa o arada yeniden yüklenirse kayboluyordu. `taken` artık soru gerçekten sorulduğunda gidiyor. Testler: `loader.test.ts` sayfa tarafı, `app.test.ts` bekletme. Üç değişiklik tek tek geri alınınca testler kırılıyor.

## Ek inceleme 10 (code review, 11. tur)

- **Gönderilemeyen kurum sorusu kayboluyordu.** Sayfa soruyu sormaya başlarken `taken` diyor ve yükleyici soruyu bırakıyor; istek oturum, insan doğrulaması ya da ağ yüzünden başlayamazsa soru hiçbir yerde kalmıyordu. Artık böyle bir soru, kutu boşsa kutuya geri konuyor (ziyaretçinin taslağı hiçbir zaman değiştirilmiyor). Test: `app.test.ts` "asks the host's question…"; 7. turdaki "boş kutuya geri konmaz" beklentisi bu kararla bilerek değişti.
- **Gövdeyi değiştiren sitelerde düğme kayboluyordu.** Düğme `<body>`'deydi; Turbo/pjax gezinmesinde gidiyordu ve yeniden çalışan betik mevcut `Justbot`'u görüp duruyordu. Tema bir kez alınamadığında da sayfa yenilenmeden düğme gelmiyordu. Düğme artık `<html>`'de; yeniden çalışan betik ilk çalıştırmanın yeniden deneme kancasını (`Symbol.for("justbot.loader.retry")`) çağırıyor. Başkasının `Justbot`'u yine olduğu gibi bırakılıyor. Test: `loader.test.ts` "lives on <html>…".
- Dört değişiklik tek tek geri alınınca testler kırılıyor.

## Ek inceleme 11 (code review, 12. tur)

- **`released` bayrağı yalnız derlenen sürüm için yeniden hesaplanıyordu.** `v1` sabitlenip aynı değişiklikte `current` `v2` yapılırsa `v1`'in kaydı `released: false` kalıyor, üretim açılmıyordu. Manifest mantığı saf bir modüle taşındı (`widget/release.mjs`) ve her derlemede her kaydın bayrağını `loader-release.json`'dan yeniden hesaplıyor. Derleme ayrıca şunlarda duruyor: sabitlenmiş bir sürüm değişirse, artık sunulmuyorsa ya da diskteki dosyası manifestle uyuşmuyorsa. Test: `widget/test/release.test.ts`. Üç kural tek tek geri alınınca testler kırılıyor.

## Ek inceleme 12 (code review, 13. tur)

- **Tema isteği 500/502 ya da ağ hatası alırsa düğme hiç çıkmıyordu.** CORS başlığı olmayan her yanıt tarayıcıda ağ hatası gibi görünüyor; betik bunu "izinsiz site" sayıp düğmeyi çizmiyordu. Artık tema ucunun her reddi (404, 429, 503) okunabilir; betik yalnız okunabilir 4xx'te düğmeyi çizmiyor, 5xx'te ve okunamayan her hatada varsayılan görünümle çiziyor. İzinsiz bir sitede bu durumda düğme çıksa bile iframe `frame-ancestors` ile reddediliyor. Testler: `loader.test.ts` "draws the default button when the chat origin is busy…", `test_widget_loader.py` 404 testleri. Dört değişiklik tek tek geri alınınca testler kırılıyor.

## Ek inceleme 13 (code review, 14. tur)

- **IME bileşimini iptal eden Esc sohbeti kapatıyordu.** Sayfanın Esc işleyicisi `isComposing`'e bakmıyordu (Enter bakıyordu). Bileşim sırasındaki Esc artık sayfaya hiçbir şey yaptırmıyor. Test: `app.test.ts` "offers a close button only once the loader links…"; denetim kaldırılınca kırılıyor.
