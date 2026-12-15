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
- **Dağıtım notu:** sohbet origin'i (`PUBLIC_CHAT_ORIGIN`) vekilde yalnız `/w/` yollarına yönlenmeli ve vekil `Host` başlığını değiştirmeden iletmeli (sayfa yalnız o host'ta cevap veriyor). Vekil yapılandırması dağıtım işinde yapılacak.

## Alternatifler

- **DOMPurify + bir Markdown kütüphanesi:** iki bağımlılık ve ~30 KB gzip ekler. HTML ayrıştırma yüzeyi kalır ve kütüphanelerin otomatik bağlantı, ham HTML gibi varsayılanlarını tek tek kapatmak gerekir. Reddedildi.
- **Preact/React:** bütçeye sığar ama bu boyutta bir sayfa için gereksiz. Panel (M7) React kullanacak; widget bağımsız kalıyor.
- **Derlemeyi imaj içinde yapmak (çok aşamalı Dockerfile):** imaj derlemesine Node ve npm ağı ekler; CI'daki "aynı mı" karşılaştırması aynı güvenceyi daha ucuza veriyor. Reddedildi.
- **Turnstile'ı ayrı bir sayfada çözüp token'ı postMessage ile geçirmek:** CSP'yi `'self'`'e indirir ama yeni bir mesaj yüzeyi açar ve SEC-103 doğrulamasını iki yöne taşır. Reddedildi.

## Sonuçlar

- Widget değişikliği yapan her PR derlemeyi de commit'lemek zorunda; CI unutulanı yakalıyor.
- jsdom renk hesaplayamadığı için kontrast axe testinde kapalı. Kontrast CSS değişkenleriyle sağlanıyor: kurum rengi API-051 ile 4,5:1'in altında kabul edilmiyor, geri kalanı sabit AA renkleri. Elle klavye turu PR'da raporlanıyor.
- SEC-026 ve SEC-100 spec'te bu karara göre güncellendi; ilgili kural ve denetim listesi metinleri de.

## Ek inceleme 1 (code review, medium: 7 bulgu)

Her bulguya regresyon testi eklendi; düzeltmeyi geri alan 13 mutantın hepsini testler yakaladı.

1. **Saat kayması yenileme döngüsü kuruyordu.** Sayfa, sunucunun `expires_at` değerini kendi saatiyle kıyaslıyordu; saat ~14 dakikadan fazla ilerideyse ya da 12 saatlik zincirin son kısa token'ında her yenileme hemen bir sonrakini tetikliyordu.
   - Oturum yanıtına `expires_in` (saniye) eklendi.
   - Sayfa bitiş anını yanıtın geldiği andan bu süreyle kendi saatinde tutuyor.
   - Ömrü iki dakikadan kısa token zincirin sonu sayılıyor: yenilenmiyor, sonuna kadar kullanılıyor, sonra yeni oturum açılıyor.
   - Zamanlayıcı en az 5 saniye bekliyor.
2. **Yazılırken Enter, akan cevabı durduruyor ve yeni soruyu göndermiyordu.** Akış sürerken Enter artık hiçbir şey yapmıyor; metin kutuda kalıyor. Cevabı yalnız "Durdur" düğmesi kesiyor.
3. **Akış sürerken bot değiştirilirse eski akışın geç gelen `meta` olayı eski konuşmayı geri getiriyordu.** Değiştirme akışı iptal ediyor; iptal edilmiş akışın olayları yok sayılıyor.
4. **Yarıda kesilen akış tam cevap gibi görünüyordu.** `done` ya da `error` gelmeden biten akış `stream_incomplete` hatası oluyor ve "cevap eksik kalmış olabilir" uyarısı çıkıyor.
5. **Turnstile hiç sonuçlanmazsa sorular sonsuza dek bekliyordu.** Zaman aşımı, süresi dolma ve desteklenmeyen tarayıcı geri çağrıları reddediyor. İki dakikalık üst sınır eklendi. Yüklenip `window.turnstile` vermeyen betik artık kalıcı olarak saklanmıyor, sonraki soruda yeniden deneniyor.
6. **Firefox'ta `Referrer-Policy: no-referrer` kullanan izinli site doğrudan erişim gibi görünüyordu.** Firefox'ta `ancestorOrigins` olmadığı için gömen origin `document.referrer`'dan okunuyor ve bu durumda boş geliyor.
   - Gömme betiği (#98) iframe'e `referrerpolicy="strict-origin-when-cross-origin"` vermek zorunda. Öğenin özniteliği sayfanın politikasının önüne geçiyor. Bu, #98'in kabul ölçütü.
   - Sayfa `origin_not_allowed` hatasını artık genel hata yerine "bu sohbet bu sayfadan açılamıyor" diye açıklıyor.
7. **Geçici bir yenileme hatası (429, 503, ağ) geçerli oturumu düşürüp yeni insan doğrulaması istiyordu.** Oturum artık yalnız 401'de düşüyor. Diğer hatalarda token yaşadıkça 15 saniyede bir yeniden deneniyor; sorular eldeki geçerli token'la sürüyor.

## Ek inceleme 2 (code review, medium: 4 bulgu)

Her bulguya regresyon testi eklendi; düzeltmeyi geri alan mutantların hepsini testler yakaladı. Yakalanmayan bir mutant boş vurguyu (`****`) açığa çıkardı; onun için de test eklendi.

1. **İnsan doğrulaması sürerken "Durdur" ve bot değiştirme etkisizdi.** Soru, token'ı iptal sinyaline bakmadan bekliyordu. Bekleme artık sinyalle yarışıyor: iptalde soru hemen bitiyor ve sayfa serbest kalıyor. Arkadaki doğrulama gözlenmeden sürüyor; sonucu bir sonraki soruda kullanılıyor.
2. **Dil değişince karşılama bölümü eski dilde kalıyordu.** İlk soruya kadar karşılama her çizimde yeni dilde yeniden kuruluyor.
3. **Firefox'ta uzun bir referrer 2048 karakter sınırını aşıp 422'ye yol açabiliyordu.** Referrer gönderilmeden önce sayfada origin'ine indiriliyor. `"null"` origin ve bozuk adres `null` sayılıyor.
4. **Açılıştan hemen sonra gelen kaçışlı işaret (`*\*Not*`) kapanış sanılıyordu.** Kapanış araması ilk iç karakterden başlıyor, böylece kaçış atlanıyor. Kapanış için en az bir karakter içerik gerekiyor.

## Ek inceleme 3 (code review, medium: 3 bulgu)

1. **Firefox'ta referrer göndermeyen sitede gömen origin bilinmiyor.** Kod değişmedi; gerekçe:
   - Sayfa yalnız `frame-ancestors`'taki izinli sitelerde çerçevelenebiliyor; bunu tarayıcı zorluyor.
   - Origin'i bilinmeyen bir çerçevede sayfa `direct_access` açıksa doğrudan erişim oturumu alıyor. Bu, aynı widget'ın bağlantısıyla zaten mümkün olandan fazlasını vermiyor.
   - `direct_access` kapalıysa sayfa "bu sohbet bu sayfadan açılamıyor" diyor.
   - Kalıcı çözüm #98'de: yükleyicinin iframe'e verdiği `referrerpolicy` özniteliği sitenin politikasının önüne geçiyor, böylece Firefox da origin'i alıyor. Origin'i `postMessage` ile almak yeni bir mesaj yüzeyi açacağı için seçilmedi.
2. **Dil düğmesi botların konuşmadığı dili de sunuyordu.** Düğme yalnız widget'ın dil listesinde öbür dil varsa çıkıyor. Varsayılan dil listede yoksa yerine listedeki dil seçiliyor.
3. **Yardımcı çağrılardaki 401 oturumu düşürmüyordu.** Geri bildirim, atıf ayrıntısı ve silmede 401 gelirse (anahtar döndürüldü, site kaldırıldı) oturum düşürülüp çağrı yeni oturumla bir kez daha deneniyor.

Düzeltmeyi geri alan 3 mutantı da testler yakaladı.

## Ek inceleme 4 (code review, medium: 2 bulgu) ve tarayıcı turu

1. **Sunucuda biten oturumla gönderilen soru genel hata veriyor ve yazılan metin kayboluyordu.** Akış başlamadan gelen 401'de oturum düşürülüp soru yeni oturumla bir kez daha gönderiliyor. Sunucuya hiç ulaşmayan soru giriş kutusuna geri konuyor.
2. **Akan cevap her parçada baştan kuruluyordu.** Bu, ekran okuyucunun cevabı tekrar tekrar okumasına ve rozetteki klavye odağının kaybolmasına yol açıyordu.
   - Cevap akarken `aria-busy="true"`; bitince bir kez duyuruluyor.
   - Canlı bölge yalnız eklemeleri izliyor.
   - Yeniden çizimde odak aynı rozet ya da kaynak kartında kalıyor.

Düzeltmeyi geri alan 5 mutantı da testler yakaladı.

**Tarayıcı turu:** gerçek derlenmiş paket, sunucunun ürettiği CSP ve sahte bir API ile başsız Chrome'da (CDP) sürüldü.
- Turnstile, Cloudflare'in test anahtarıyla CSP altında yüklendi.
- Klavye turu sırası: menü → aydınlatma bağlantısı → bot kartları → giriş → gönder.
- Kart Enter ile seçildi, soru Enter ile gönderildi.
- Cevapta kalın, numaralı liste, rozetler ve bağlantı doğru çıktı; `<img onerror>` metin olarak kaldı ve sayfada hiç `img` öğesi yok.
- Rozet Enter ile kaynak panelini açtı; panel Esc ile kapandı ve odak rozete döndü.
- Ret kartı, 👎 + neden, İngilizceye geçiş, iki adımlı silme ve kalan hak göstergesi çalıştı.
- Konsolda tek hata favicon 404'ü.
- Gizlilik notu SEC-132'ye uyacak biçimde "en çok 90 gün" olarak düzeltildi; kurum süreyi kısaltabiliyor.

## Ek inceleme 5 (code review, medium: 2 bulgu)

1. **Geç biten bir yenileme, bu arada açılan yeni oturumu bozabiliyordu.** Başarılı yenileme yeni token'ın üzerine eskisini yazabiliyor, 401'le biten yenileme de yeni oturumu düşürebiliyordu. Yenilemenin sonucu artık yalnız başladığı oturuma uygulanıyor; oturum o arada değiştiyse sonuç yok sayılıyor.
2. **Akış sürerken bot değiştirilince yeni bota eski istek bitene dek soru sorulamıyordu.** Ayrıca eski soru yeni botun giriş kutusuna düşebiliyordu.
   - Değiştirme sayfayı hemen serbest bırakıyor.
   - Eski sorunun sonu, yerine geçen sorunun durumuna (Durdur düğmesi, kalan hak, menü) ve giriş kutusuna dokunmuyor.

Düzeltmeyi geri alan 5 mutantı da testler yakaladı; biri yakalanana kadar test güçlendirildi.

## Ek inceleme 6 (code review, medium: 4 bulgu)

1. **Hak yenilendiğinde "hakkınız doldu" uyarısı ekranda kalıyordu.** Hak uyarısı yalnız kendisi yazıldıysa ve artık geçerli değilse siliniyor; silme onayı gibi başka bildirimlere dokunulmuyor.
2. **`render()` sırasında çalışan bir Turnstile geri çağrısı (ör. desteklenmeyen tarayıcı) bileşeni geride bırakıyordu.** Bileşen render döndükten sonra kaldırılıyor.
3. **Maskelenmiş üst sayfa (`ancestorOrigins` = `"null"`) origin sanılıyordu.** Artık boş referrer gibi "origin yok" sayılıyor.
4. **IPv6 adresli gömme sitesi sessizce CSP'nin dışında kalıyordu.** CSP'nin host dilbilgisinde IPv6 literali yok, yani böyle bir site widget'ı hiçbir zaman çerçeveleyemez. Widget'ın izinli siteleri kaydedilirken IPv6 adresi artık 400 ile reddediliyor. Platformun kendi sohbet origin'i bu kuraldan etkilenmiyor.

Düzeltmeyi geri alan 5 mutantı da testler yakaladı.

## Ek inceleme 7 (code review, medium: 2 bulgu)

1. **Hak bitince kilitlenen sayfa, sıfırlanma zamanı geçince de kilitli kalıyordu.** Kilidi açacak bir yenileme gelmeyebiliyordu; zincirin son token'ında hiç gelmiyor. Sayfa artık sıfırlanma anında kilidi kendisi açıyor. Bekleme en az 5 saniye, en çok 24 saat; zaman bilinmiyorsa 1 dakika sonra açılıyor. Sayfanın saati ileri gidiyorsa sunucu bir kez daha reddediyor; hak sunucuda sayılmaya devam ediyor.
2. **Akış içinde `error` olayıyla reddedilen soru (meşgul, hak bitti) kayboluyordu.** Bunun için yalnız cevap içeriği (`delta`, `replace`, `citations`) "cevaplandı" sayılıyor. İçerik gelmeden biten soru, hata ya da `error` olayıyla bittiyse giriş kutusuna geri konuyor.

Düzeltmeyi geri alan 5 mutantı da testler yakaladı.

## Ek inceleme 8 (code review, medium: 1 bulgu, güvenlik)

**Sayfa backend'in cevap verdiği her host'ta sunuluyordu.** API ve panel origin'leri de buna dahildi; üstelik bu host'larda çerçevelenebiliyordu. Turnstile'ın dış betiği ve bot cevabı, panel oturum çerezlerinin bulunduğu origin'de çalışabilirdi. Bu, SEC-100 ve SEC-102'nin dayandığı origin ayrımını bozuyordu.
- `/w/` sayfası ve dosyaları artık yalnız `Host` başlığı sohbet origin'inin host'u olan isteğe cevap veriyor; diğer her host genel 404 alıyor.
- Ara katman `X-Frame-Options`'ı yalnız kendi CSP'sini taşıyan yanıtta, yani sayfanın kendisinde atlıyor. Aynı yoldaki 404 ve hata yanıtları `DENY` almaya devam ediyor.
- Vekil `Host`'u değiştirmeden iletmeli; dağıtım notuna eklendi.

Düzeltmeyi geri alan 3 mutantı da testler yakaladı. Rota, başlık ve kiracı izolasyonu suite'leri yeşil.

## Ek inceleme 9 (code review, medium: 3 bulgu)

1. **Host karşılaştırması harfi harfineydi.** `chat.uni.edu:443` ya da sondaki nokta 404 alıyordu. Karşılaştırma artık büyük-küçük harfe, sondaki noktaya ve şemanın varsayılan portunun yazılmasına bakmıyor. Vekilin `Host`'u değiştirmeden iletmesi gerekiyor; bu, dağıtım notunda yazılı. Upstream adını (`api:8000`) gönderen bir vekil bilerek 404 alıyor.
2. **Örnek soru düğmesi kullanıcının yazdığı taslağı siliyordu.** Giriş kutusu yalnız soru oradan geldiyse boşalıyor; geri verme de yalnız o soru için yapılıyor.
3. **Bot seçilmeden sorulan soru sessizce yok sayılıyordu.** Sunucu otomatik yönlendirme yapmıyor; birden çok botta bot kimliği şart.
   - Kart ekranında sorulan soruda sayfa "önce bir asistan seçin" diyor, odağı ilk karta taşıyor ve metni kutuda bırakıyor.
   - Hiç bot yoksa giriş kapalı.

Düzeltmeyi geri alan 8 mutantın 7'sini testler yakaladı. Kalan mutantın gösterdiği koşul (boş host) gereksizdi, çünkü beklenen host hiçbir zaman boş değil; kaldırıldı.

## Ek inceleme 10 (code review, medium: 1 bulgu)

**Akış sürerken açılan kaynak paneli kapanınca odak kayboluyordu.** Paneli açan rozet, akışın yeniden çizdiği cevapla birlikte sayfadan kalkıyordu. Rozet ve kaynak kartları artık atıf kimliğini taşıyor. Panel kapanırken açan öğe yerinde değilse odak aynı türden, aynı atfın yeni öğesine gidiyor; o da yoksa giriş kutusuna.

Düzeltmeyi geri alan 4 mutantı da testler yakaladı.

## Ek inceleme 11 (code review, medium: 2 bulgu)

1. **Turnstile site anahtarı tanımlı değilse her soru doğrulama hatası veriyordu.** Sayfa artık anahtar yoksa bir kez "sohbet şu an kullanılamıyor" diyor ve doğrulamayı denemiyor.
   - İnsan doğrulamasız oturum yok (SEC-064); istemciye bir geliştirme baypası konmadı.
   - Yerel ve test kurulumunda Cloudflare'in her zaman geçen test anahtarları kullanılıyor (site `1x00000000000000000000AA`).
2. **Askıya alınmış kurumun sayfası:** kod değişmedi. `frame_origins`'in kullandığı `widget_lookup_public` (migration 017) kurumun `active` olmasını zaten şart koşuyor; askıya alınmış kurumun sayfası 404 alıyor. Bu davranış bir testle kilitlendi.

Düzeltmeyi geri alan 2 mutantı da testler yakaladı.

## Ek inceleme 12 (code review, medium: 1 bulgu)

**SEC-103'ün iframe `sandbox` değerinde `allow-forms` yok; tarayıcı soru ve 👎 formlarının gönderimini engelleyecekti.** Sayfada artık hiç `<form>` yok: soru Gönder düğmesinin tıklamasıyla ve Enter'la, geri bildirim düğme tıklamasıyla gönderiliyor. Sandbox gevşetilmedi; `allow-forms` eklemek gereksiz bir yetki olurdu.

Düzeltmeyi geri alan 3 mutantı da testler yakaladı; biri yakalanana kadar test güçlendirildi.

## Ek inceleme 13 (code review, medium: 1 bulgu, tekrar)

Firefox'ta referrer göndermeyen site bulgusu Ek inceleme 3/1'in tekrarı; karar değişmedi. Gömme betiğinin iframe'e `referrerpolicy="strict-origin-when-cross-origin"` vermesi #98'in kabul ölçütü olarak issue'ya yazıldı. Yükleyici (#98) gelene dek sayfa yalnız doğrudan bağlantıyla (QR, WebView) kullanılıyor.
