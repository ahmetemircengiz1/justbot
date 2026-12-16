# Yönetim paneli iskeleti (`/admin`)

- **Tarih:** 2026-12-15
- **Durum:** kabul edildi
- **İlgili:** Spec 05 §6, API-060, API-061, SEC-043…048, SEC-100, SEC-101; issue #106

## Bağlam

M7'deki tüm ekranlar aynı temel üzerine kurulacak: giriş ve zorunlu iki adımlı doğrulama, oturum yenileme, kurum seçimi, rol bazlı menü ve panelin nasıl sunulacağı. Spec 05 §6 React + TS + Vite, react-query ve zod istiyor; panel ile API aynı origin'de.

## Karar

- **Paket:** `panel/`; React 19, TypeScript (strict, `noUncheckedIndexedAccess`), Vite, `@tanstack/react-query`, zod. Bağımlılıklar tam sürümle sabit, lisansların hepsi MIT/ISC/Apache/BSD (GPL yok), `npm audit` temiz.
  - ESLint (typescript-eslint strict, react-hooks) `--max-warnings 0`. typescript-eslint TS 7'yi desteklemediği için panel TS 6.0.3 kullanıyor (widget TS 7'de kalıyor).
  - Yönlendirici kütüphanesi yok: `/admin` altında History API ile çalışan küçük bir `parseRoute/href` çifti (`src/router.ts`). Kimlikler biçim denetiminden geçmeden ekrana ulaşmıyor.
- **Sunum:** Vite çıktısı `backend/app/static/panel`'e yazılıp commit'leniyor; CI kilitli bağımlılıklarla yeniden derleyip farkı reddediyor (barındırılan sayfayla aynı model). Backend imajı Node gerektirmiyor.
  - `routers/panel_page.py`: `/admin`, `/admin/{sayfa}` aynı statik kabuğu, `/admin/assets/{ad}` derlenmiş dosyaları veriyor. Kabuk veri taşımıyor; her veri `/admin/api` üzerinden oturumla geliyor.
  - Yalnız panel origin'inin `Host`'unda sunuluyor; API ya da sohbet host'unda 404.
  - CSP: `default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`. `X-Frame-Options: DENY` kalıyor. Satır içi betik taşıyan ya da olmayan bir dosyayı adlandıran derleme açılışta reddediliyor.
  - Sayfa yolları `/admin/api/...` ve `/admin/assets/...` ile hiç eşleşmiyor (Starlette yol dönüştürücüsü `panelscreen`): orada bilinmeyen yol 404, var olan uca yanlış yöntem 405, sondaki eğik çizgi yönlendirmesi çalışıyor (property testi).
  - JS bütçesi 200 KB gzip (bugün 109 KB; çoğu React ve zod).
- **Oturum:** panel çerezleri görmüyor (HttpOnly). İstemci (`src/api/client.ts`):
  - durum değiştiren her çağrıya `X-Justbot-CSRF: 1` ekliyor (SEC-047); Origin'i tarayıcı koyuyor;
  - 401'de bir kez `/auth/refresh` deniyor; eşzamanlı 401'ler tek yenilemeyi paylaşıyor (yenileme anahtarı her kullanımda döndüğü için ikinci yenileme tekrar oynatma sayılırdı, SEC-046); olmazsa oturum kapanıp girişe dönülüyor;
  - her yanıtı zod şemasıyla denetliyor; beklenmeyen biçim hata sayılıyor.
  - Hata metni sunucunun yerelleştirilmiş `title`'ı; ağ hatası gibi istemci durumları panelin kendi metni. Ham hata hiç gösterilmiyor.
- **Giriş akışı:** giriş → (TOTP kayıtlıysa) doğrulama ya da kurtarma kodu, (değilse) zorunlu kurulum (SEC-044): gizli anahtar dörtlü gruplarla ve `otpauth://` bağlantısıyla gösteriliyor, kod doğrulanınca anahtar sayfadan kalkıyor, kurtarma kodları bir kez gösteriliyor ve "kaydettim" işaretlenmeden devam edilemiyor.
  - İkinci adımı yarım kalmış bir oturum bulunursa (oturum tüm sekmelerde ortak; başka sekme onu bitiriyor olabilir) hiçbir şey kapatılmıyor: "yarım giriş" ekranı yeniden denemeyi ya da istenirse girişe baştan başlamayı sunuyor.
  - Parola her denemeden sonra kutudan siliniyor.
- **Yeniden doğrulama (SEC-045):** `useStepUp()` hassas bir işlemi çalıştırıyor; sunucu `step_up_required` derse güncel TOTP kodunu bir iletişim kutusunda (`<dialog>`, tarayıcı `confirm()` değil) isteyip işlemi bir kez daha deniyor. Sonraki ekranlar (anahtar döndürme vb.) bunu kullanacak.
- **Kurum ve rol (API-060):** kurumlar `GET /admin/api/institutions`'tan; menü role göre süzülecek, ama yetki her zaman sunucuda. Üyesi olunmayan bir kurumun adresi "sayfa bulunamadı" ile aynı cevabı alıyor.
- **Erişilebilirlik:** etiketli alanlar, `aria-invalid` + `aria-describedby` ile bağlı hatalar, `role=alert` / `role=status`, içeriğe geç bağlantısı, gezinmede odağın ana içeriğe taşınması, görünür odak halkası; her ekran vitest içinde axe-core'dan geçiyor.
- **Dil:** TR + EN; kayıtlı seçim, yoksa tarayıcı dili, yoksa Türkçe. `Accept-Language` sunucu mesajlarını da aynı dile çeviriyor.

## Alternatifler

- **Ayrı bir statik sunucu ya da Caddy'den sunmak:** prod'da yine mümkün (M11), ama yerelde ve CI'da backend'in aynı CSP ve host kuralını uygulaması tek bir denetlenen yol sağlıyor.
- **react-router / TanStack Router:** birkaç ekran için gereksiz bağımlılık; ihtiyaç büyürse eklenebilir.
- **`zod/mini`:** paketi küçültür; bugün bütçenin çok altındayız, okunabilirlik için tam zod.
- **Oturum durumunu yerel depoda tutmak:** çerezler HttpOnly; panel durumu her açılışta sunucudan öğreniyor, tarayıcıda oturum bilgisi saklanmıyor.

## Sonuçlar

- Yerelde panel `PUBLIC_PANEL_ORIGIN`'in host'unda açılıyor (varsayılan `http://localhost:8082`); tek backend portuyla denemek için `PUBLIC_PANEL_ORIGIN=http://localhost:8000` verilebilir (`docs/runbooks/panel-yerel.md`).
- Sonraki M7 ekranları `src/pages/` altına ekleniyor; her biri yönlendiriciye bir rota, menüye rol koşullu bir öğe ve vitest + axe testi getiriyor.

## Ek inceleme 1 (code review, 1. tur)

- **Bilinmeyen POST'lar 405 alıyordu.** Yalnız GET kabul eden `/admin/{sayfa}` yolu her yolla kısmen eşleştiği için `/admin` altındaki bilinmeyen bir POST/PUT/PATCH/DELETE her host'ta 404 yerine 405 alıyordu; bu, sayfa rotasının varlığını panel dışındaki host'larda da belli ediyordu. Aynı yola diğer yöntemler için yalnız genel 404 dönen bir rota eklendi. (Bu ilk hâli API'deki 405'leri de 404'e çeviriyordu; 3. turda düzeltildi.) Test: `test_unknown_paths_are_a_404_for_every_method_and_host`; rota kaldırılınca kırılıyor.

## Ek inceleme 2 (code review, 2. tur)

- **Yenileme hatasında oturumdan atılma.** 429, 503, 5xx ya da ağ hatası da "oturum bitti" sayılıyordu. Artık yalnız yenilemenin 401 ile reddi çıkış yaptırıyor; diğerleri yeniden denenebilir hata olarak gösteriliyor ve oturuma dokunulmuyor.
- **İki sekmenin aynı anda yenilemesi oturumu kapatıyordu.** Yenileme anahtarı her kullanımda dönüyor ve eskisinin ikinci kullanımı tüm aileyi iptal ediyor. Yenileme artık sekmeler arası bir Web Lock (`navigator.locks`) içinde yapılıyor; kilidi alan sekme önce isteği olduğu gibi yineliyor (başka sekme çerezleri yenilemiş olabilir), yalnız hâlâ 401 alırsa yeniliyor.
- **Bekleyen hassas işlemler asılı kalabiliyordu.** `useStepUp` tek bekleyen tutuyordu; ikinci istek ilkini eziyor, ekrandan çıkınca bekleyen hiç sonuçlanmıyordu. Artık bir kuyruk var: doğru kod hepsini yeniden çalıştırıyor, vazgeçmek ya da ekrandan ayrılmak hepsini `step_up_cancelled` ile bitiriyor.
- **100'den fazla kurum.** Kurum listesi yalnız ilk sayfayı okuyordu. Artık tüm sayfalar (`next_cursor`) okunuyor; sonsuz bir listeye karşı 50 sayfa sınırı var.
- **HEAD/OPTIONS 405.** 1. turdaki düzeltme bu iki yöntemi kapsamıyordu; artık `/admin` ve `/admin/{sayfa}` için onlar da genel 404.
- Testler: `client.test.ts` (iki yeni), `stepup.test.tsx`, `app.test.tsx` (101 kurum), `test_panel_page.py`. Altı düzeltme tek tek geri alınınca ilgili testler kırılıyor.

## Ek inceleme 3 (code review, 3. tur)

- **API'nin 405 ve eğik çizgi cevapları bozulmuştu.** Sayfa yolları `/admin/api/...`'yi de tam eşliyordu; var olan bir uca yanlış yöntem 404 alıyor (`test_audit_log` kırıldı), sondaki eğik çizgi yönlendirmesi duruyordu. Sayfa yolları artık `api/` ve `assets/` ile başlayan hiçbir yolla eşleşmiyor (`panelscreen` dönüştürücüsü, `is_shell_path` ile aynı ifade); derlenmiş dosya adresinde GET dışı yöntemler genel 404. Test: `test_the_api_keeps_its_own_method_and_slash_answers`; ifade gevşetilince kırılıyor.
- **Kabuk ayrı bir kurum sorgusu kullanıyordu.** Aynı anahtarı paylaşan iki farklı fonksiyon vardı; kabuğun fonksiyonu yarım oturumu (403) çıkışa çevirmiyordu. Artık ikisi aynı sorgu tanımını kullanıyor. Test: bağlantı geri gelince yeniden çekmede 403 → çıkış ve giriş ekranı. Not: eski hâle dönen mutant bu testte sağ kalıyor, çünkü aynı anahtarlı iki gözlemciden yeniden çekmede girişteki fonksiyon çalışıyor; düzeltme tek tanımı garanti ediyor.
- **Reddedilen yenilemeden sonra bekleyen çağrılar yeniden yeniliyordu.** Her biri yeni bir `/auth/refresh` gönderip çıkışı tekrar tetikliyordu. Artık ret bir kez kaydediliyor (`ended`); bekleyenler hemen 401 ile bitiyor, çıkış bir kez çağrılıyor; başarılı giriş kaydı siliyor. Test: `client.test.ts` "refuses a session once". `end()` içindeki ikinci koruma savunma amaçlı (bekleyenler zaten erken dönüyor); onu kaldıran mutant eşdeğer.

## Ek inceleme 4 (code review, 4. tur)

- **Uzun yol 422 alıyordu (nit).** Yol parametrelerindeki uzunluk sınırı host denetiminden önce çalışıyor ve her host'ta 422 dönüyordu; bu da rotanın varlığını belli ediyordu. Sınırlar kaldırıldı: sayfa adı hiçbir yerde kullanılmıyor, dosya adı yalnız bilinen dosyalarla karşılaştırılıyor. Test: `test_a_long_path_is_no_different`; sınır geri konunca kırılıyor.

## Ek inceleme 5 (code review, 5. tur)

- **Kalan kurtarma kodu sayısı gösterilmiyordu.** Kurtarma koduyla girişte sunucunun verdiği sayı atılıyordu; kullanıcı kodlarının bittiğini fark etmeden kilitlenebilirdi. Panel açılınca sayı bir uyarı olarak gösteriliyor. Test: `app.test.tsx` "uses a recovery code…".
- **Sonraki bir yenileme hatası paneli kapatıyordu.** Kabuk yalnız sorgu `success` iken çiziliyordu; react-query v5'te başarısız bir yeniden çekme durumu `error` yapıyor. Artık liste bir kez geldiyse panel kalıyor, hata içinde gösteriliyor. Test: "keeps the panel when a later refetch fails".
- **Bozuk panel derlemesi ilk istekte fark ediliyordu.** `create_app` artık kabuğu açılışta okuyor (her ortamda); eksik dosyalı ya da satır içi betikli derleme uygulamayı başlatmıyor. Test: `test_create_app_refuses_a_broken_panel_build`.
- Üç düzeltme tek tek geri alınınca testler kırılıyor.

## Ek inceleme 6 (code review, 6. tur)

- **Web Locks olmayan tarayıcılarda sekmeler arası kilit yoktu.** `navigator.locks` yoksa artık `localStorage` üzerinde süreli bir kira kilidi kullanılıyor (`src/lib/storageLock.ts`): kira yazılıyor, kısa bir bekleyişten sonra geri okunuyor, son yazan tutuyor; süresi dolmuş kira (kapanan sekme) devralınıyor; depolama engelliyse iş kilitsiz çalışıyor. Bu kesin bir kilit değil, en iyi çaba; kilit içinde çağrının önce olduğu gibi yinelenmesi kalan yarışı zararsız kılıyor. Testler: `storageLock.test.ts` (sıra, aynı anda boş görme, devralma, hata ve engelli depolama).
- **Kilit tutulurken askıda kalan istek tüm sekmeleri bekletiyordu.** Kilit içindeki yineleme ve yenileme artık 15 sn ile sınırlı; süre dolunca ağ hatası, kilit serbest. Testler: `client.test.ts` "bounds the calls…", "bounds the repeated call…".
- Dört değişiklik tek tek geri alınınca testler kırılıyor.

## Ek inceleme 7 (code review, 7. tur)

- **Kira, tutucunun ihtiyacından kısaydı.** Kilit içinde iki sınırlı çağrı (2 × 15 sn) olabiliyor, kira ve bekleme süresi 20 sn'ydi; süresi dolan bekleyen işi kilitsiz çalıştırıp aynı yenileme anahtarını ikinci kez kullanabiliyordu. Kira 45 sn oldu ve kirayı hiç alamayan bekleyen artık kilitsiz çalışmıyor, ağ hatasıyla bitiyor (depolama tümden kullanılamıyorsa iş yine çalışıyor: o durumda hiçbir sekme kilitleyemez).
- **Aynı sekmenin iki isteği aynı sahipti.** Sahip kimliği sekme başına bir kezdi; aynı anda boş gören iki istek ikisi de tutucu sayılabiliyordu. Her istek artık kendi sahibi.
- Testler: `storageLock.test.ts` (üç yeni). Üç değişiklik tek tek geri alınınca kırılıyor.

## Ek inceleme 8 (code review, 8. tur)

- **İkinci sekme yarım girişi bozuyordu.** Kurum sorgusu 403 görünce çıkış yapıyordu; çerezler tüm sekmelerde ortak olduğundan başka sekmede süren TOTP kurulumu ya da doğrulaması iptal oluyordu. Artık hiçbir şey kapatılmıyor; "yarım giriş" ekranı "yeniden dene" ve (yalnız istenirse) "baştan başla" sunuyor.
- **Başarısız çıkış, çıkılmış gibi görünüyordu (güvenlik).** Çıkış isteği ağ ya da sunucu hatasıyla düşse de giriş ekranı açılıyordu; ortak bilgisayarda sonraki kişi sayfayı yenileyip hesaba girebilirdi. Artık çıkış yalnız sunucu 204 (oturum bitti) ya da 401 (oturum yok) dediğinde tamamlanıyor; diğer hatalarda panel açık kalıyor ve hata gösteriliyor.
- Testler: `app.test.tsx` (yarım giriş iki yerde, başarısız ve 401'li çıkış). Üç değişiklik tek tek geri alınınca kırılıyor.
