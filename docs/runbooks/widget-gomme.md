# Widget'ı bir siteye gömme

<!-- Herkese açık dokümantasyon sitesine bu dosyadan yayımlanır (scripts/public_api_docs.py); internal işaretli bloklar çıkarılır. -->

<!-- internal -->
Bu kılavuz kurumun web ekibi içindir. Ayrıntılar ve gerekçeler: `docs/kararlar/2026-12-15-widget-yukleyici.md`.
<!-- /internal -->

## 1. Panelden alınacaklar

- Widget kimliği (`wdg_…`) ve yayın anahtarı (`pk_live_…`).
- Gömülecek sitenin origin'i widget'ın **izinli siteleri** arasında olmalı (ör. `https://www.uni.edu.tr`). Listede olmayan sitede düğme hiç görünmez ve sohbet sayfası çerçevelenmez.

## 2. Snippet

Sayfanın `</body>` etiketinden hemen önce:

```html
<script src="https://chat.<alan>/widget/v1/widget.js"
        integrity="sha384-…" crossorigin="anonymous"
        data-widget="wdg_…" data-key="pk_live_…" async></script>
```

- `integrity` değeri panelde gösterilir. Değeri değiştirmeyin; tarayıcı uyuşmayan dosyayı çalıştırmaz.
<!-- internal -->
- Kaynağı: `backend/app/static/loader/manifest.json`.
<!-- /internal -->
<!-- internal -->
- Platform ekibi için: bir sürümün snippet'i ilk kez bir kuruma verilmeden önce o sürüm `widget/loader-release.json` → `released` altına özetiyle yazılır. Üretim ortamı sabitlenmemiş sürümle açılmaz; sabitlenmiş sürüm bir daha değişmez, değişiklik yeni sürümle gelir.
<!-- /internal -->
- İsteğe bağlı öznitelikler:
  - `data-bot="bot_…"` sohbeti belirli bir asistanla açar.
  - `data-lang="tr"` ya da `"en"` arayüz dilini sabitler. Verilmezse sayfanın `lang`'ı, o da yoksa ziyaretçinin tarayıcı dili, en son widget'ın varsayılan dili kullanılır.
- Düğmenin rengi ve köşesi paneldeki tema ayarından gelir.

## 3. Sitenin CSP'si

Site Content-Security-Policy kullanıyorsa sohbet origin'ini şu yönergelere ekleyin:

```
script-src  https://chat.<alan>
connect-src https://chat.<alan>
frame-src   https://chat.<alan>
```

Satır içi stil izni (`'unsafe-inline'`) gerekmez.

## 4. JavaScript'ten kullanım

```js
Justbot.open();                 // sohbeti açar
Justbot.close();                // kapatır (konuşma korunur)
Justbot.ask("Harç ne kadar?");  // açar ve soruyu sorar; geçersiz metinde false döner
```

`ask` yalnız 1–1.000 karakterlik metni kabul eder. Cevaplar ve konuşma kurumun sayfasına hiçbir zaman geri gelmez.

## 5. Sorun giderme

- **Düğme görünmüyor:**
  - Sitenin origin'i izinli siteler listesinde birebir mi (şema, alan adı, port)?
  - Tarayıcı konsolunda `integrity` hatası var mı?
  - CSP `script-src` ve `connect-src` sohbet origin'ini içeriyor mu?
- **Sohbet açılıyor ama boş:** CSP `frame-src` sohbet origin'ini içeriyor mu?
- **Sitenin `Referrer-Policy`'si `no-referrer`:** sorun olmaz; betik iframe'e kendi referrer politikasını verir.
