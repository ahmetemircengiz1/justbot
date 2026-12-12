# DOCX, HTML, Markdown ve düz metin ayrıştırma

- **Tarih:** 2026-12-12
- **Durum:** kabul edildi
- **İlgili:** Spec 02 ING-022, ING-023, ING-011, ING-012; Spec 04 SEC-020; issue #41

## Bağlam

PDF dışındaki türler (DOCX, HTML, MD, TXT, panel notu) için yapı (başlık, liste, tablo) korunmalı. HTML'de gizli metin, yükleyen kişinin görmediği talimatları modele taşımanın yoludur (ING-023, SEC-020); kaldırılması bir güvenlik gereğidir, kalite tercihi değil.

## Karar

### Kütüphaneler
Tümü sandbox imajında, sürümleri sabit, hash doğrulamalı:
- trafilatura 2.4.0 (Apache-2.0);
- lxml 6.2.1 (BSD-3);
- markdown-it-py 4.3.0 (MIT).

trafilatura'nın bağımlılıkları da izinli lisanslı: courlan, htmldate, dateparser, regex, certifi (MPL-2.0), urllib3. GPL/AGPL yok.

### Gizli içeriğin temizlenmesi
`parser/app/parsers/markup.py` sayfa metninden önce, tarayıcının göstermeyeceği her şeyi siler:
- **Etiketler:** script, style, noscript, template, iframe, object, svg, math ve form girdileri.
- **Yorumlar ve işleme yönergeleri.**
- **Gizleme öznitelikleri:** `hidden`, `aria-hidden="true"`.
- **CSS ile gizleme** (`parser/app/parsers/css.py`), satır içi stilden ve sayfanın kendi `<style>` kurallarından:
  - display:none, visibility:hidden|collapse, content-visibility:hidden;
  - 1px'ten küçük punto (pt, em, % dahil; `small`, `inherit` gibi anahtar sözcükler gizli sayılmaz);
  - 0,05'ten düşük opaklık ya da metin rengi alfası (`transparent`, `#0000`, `rgba(...,0.01)`, `hsl(... / 0)`);
  - 0,05'ten küçük ölçek (`scale`, `scaleX`, `scale3d`, `scale` özelliği);
  - yaklaşık 1000px ya da daha fazla sayfa dışına itme: `left` ve `text-indent` iki yönde; `top`, `margin-top`, `margin-left` yalnız yukarı/sola, `right` ve `bottom` yalnız pozitif değerle (em, vw, % dahil). Aşağı itilen metin kaydırınca görünür, silinmez;
  - kırpma (`clip: rect` ≤ 1px, `clip-path: inset(≥50%)`, sıfır daire);
  - gizli taşmalı, 2px'ten dar ya da alçak kutu (yalnız mutlak birimde; yüzde, bilinmeyen bir üst öğeye göredir, sayılmaz).
  - Bozuk değerler (`#zzzz`, `inset(1.2.3%)`) hata vermez, gizlemez sayılır.
  - Değerler tarayıcı gibi okunur: CSS yorumları atılır, kaçışlar (`\6e one`) çözülür, aynı bloktaki sonraki bildirim kazanır (öncekisi `!important` değilse).
  - Eşikler silme yönüne eğilimli: gizli bir talimat, kaybolan 1px'lik bir kelimeden kötüdür.
- **Kademeli birleştirme (cascade):** her özellik için kazanan bildirim `!important`, satır içi, özgüllük (id, sınıf, etiket) ve sıra ile seçilir; karar bu değerlerle verilir. Böylece `.tab{display:none} .tab.active{display:block}` aktif sekmeyi korur; gizli taşma ve küçük kutu farklı kurallardan gelse de birleşir.
  - Seçici; etiket, sınıf ve id ile alt öğe, çocuk ve kardeş zinciri boyunca eşlenir.
  - Yalnız yazdırmaya, hover'a ya da odağa özgü kurallar ve keyframes yok sayılır.
  - Ekran boyutu sorguları her zaman geçerli sayılır, yani fazla silinir.
  - **Koşulu değerlendirilmeyen kurallar** (öznitelik seçicisi, pseudo-class, bir `@media`/`@supports` bloğu) gizleyebilir ama kesin kuralların gizlediğini yeniden gösteremez: öğe, tüm kurallarla ya da yalnız kesin kurallarla gizli çıkarsa silinir. Aksi halde `.s[data-yok]{display:block}` gibi tarayıcıda hiç uygulanmayan bir kural gizli talimatı açığa çıkarırdı.
  - Gizlenen öğe içindekilerle birlikte gider; içindeki bir çocuğun kendini `visibility:visible` ile yeniden göstermesi dikkate alınmaz (fazla silinir).
- **Bilinen gizleme sınıfları:** `d-none`, `sr-only`, `visually-hidden` vb.

**Sınırlar:**
- Dış stil dosyaları sandbox'ta yok; onların gizlediği metin kalır. Kalan talimat riski #43'ün enjeksiyon taramasına düşer.
- Kural eşleştirmesi memoize edilir ve 500.000 adımlık bir bütçeyle sınırlıdır. Bütçeyi aşan sayfa yarım temizlenmiş okunmaz, `too_large` ile reddedilir (kapalı başarısız).

### HTML
- Temizlenen sayfadan trafilatura ana içeriği alır (menü, çerez bandı, alt bilgi gider). XML çıktısı başlık seviyeleriyle bloklara çevrilir.
- trafilatura hiçbir şey bulamazsa ya da görünür metnin beşte birinden azını tutarsa tüm temiz sayfa okunur. Örnek: bağlantı listelerinden oluşan YTÜ mevzuat sayfası, trafilatura'da tek paragrafa iniyordu. Yüklenen belgede içerik kaybı, bir menüyü tutmaktan kötüdür.
- trafilatura'nın tablo işleme maliyeti her satır için satır genişliğinin (span dolgusu dahil) karesi kadar: `is_padding_cell` her boş hücrede satırın tüm metnini yeniden birleştiriyor. Satırlar üzerinden genişlik² toplamı 2.000.000'u aşan sayfada trafilatura atlanır, temiz sayfanın tamamı doğrusal sürede okunur. Ölçek: 50 satır × 256 hücre 2,3 sn; 1.000 satır × 10 sütunluk sıradan tablo 100.000.
- Satır başına span dolgusu 256 boş hücreyle sınırlı; sonrasında hücre metni yine eklenir, yalnız hizalama kayar.
- **Kayıplar:** trafilatura `ol start` ve `rowspan` bilgisini taşımaz. libxml2 256'dan derin iç içe geçmede durur; böyle bir sayfa `empty_document` olur.

### Markdown ve panel notu
- markdown-it ile HTML'e çevrilir (CommonMark + tablo + üstü çizili, ham HTML açık), sonra HTML gibi temizlenip okunur.
- Böylece `<div hidden>` içine konmuş Markdown da tarayıcıdaki gibi gizli sayılır ve atılır.
- Kod içindeki HTML (`` `<div hidden>` ``) görünür metin olarak kalır.

### Düz metin
- Gerçek bir HTML etiketi içermiyorsa (kapanan `<etiket ...>` ya da `<!--`) metin aynen korunur.
- Etiket içeriyorsa HTML olarak temizlenir; gizli kısımlar ve etiketler atılır.
- Yapı sezgileri:
  - boş satırla ayrılmış paragraf;
  - tek başına kısa ve tamamen büyük harfli satır → başlık;
  - madde işaretli satırlar → liste;
  - `MADDE n` → yeni paragraf.
- Düz metin başlığı güvenilir biçimde işaretleyemediği için kalite raporunda yapı kuralı uygulanmaz (`judge_structure=False`).
- Blok sınırından (100.000) fazla paragraflı düz metin ya da Markdown (ör. kelime listesi) reddedilmez; komşu paragraflar bloklara paketlenir, yapı kaybolur.

### Tablolar (ortak)
- Boş satır ve sütunlar atılır; 64'ten fazla dolu sütun varsa 64. sütundan sonrakilerin metni son sütunda birleştirilir, kaybolmaz. Kullanılan sütunlar hücreler üzerinden tek geçişte bulunur; satır × en geniş satır boyutunda matris kurulmaz.
- XML bildirimiyle başlayan XHTML sayfalar okunur (bildirim ayrıştırmadan önce atılır).

### DOCX
- **Arşiv:** zipfile ile, worker'daki sınırların aynısı sandbox'ta da uygulanır (savunma derinliği): ≤ 2.000 girdi, ≤ 100 MB açılmış boyut, ≤ 100:1 sıkıştırma oranı, şifreli girdi ve makro bölümü yok.
- **Okuma:** her bölüm zipfile'ın bildirilen boyutla sınırlı, CRC denetimli okumasıyla alınır. Bozuk sıkıştırma (`zlib.error`) → `corrupt_document`.
- **XML:** DTD, entity ve ağ yok; DOCTYPE görülürse reddedilir.
- **Stil kalıtımı:** run özelliği (gizli, kalın) doğrudan biçimden, karakter stilinden, paragraf stilinden, son olarak belge varsayılanlarından (`w:docDefaults`) gelir. Stil belirtmeyen paragraf ve run, varsayılan paragraf/karakter stilini (`w:default="1"`) alır; birden çok varsayılan varsa Word gibi sonuncusu (ECMA-376 §17.7.4.17).
- **Başlıklar:**
  - stil adı (basedOn zinciri) "heading n" ya da "Title", veya bir anahat seviyesi varsa başlıktır;
  - YTÜ yönergelerinde başlıklar çoğunlukla stilsiz, kalın, kısa satırlar. Bu yüzden tamamı kalın, en fazla 100 karakter, noktalamayla bitmeyen, madde/bent olmayan paragraf da başlıktır: tamamı büyük harfse seviye 1, değilse seviye 2. Word'ün rakamla numaraladığı böyle satırlar ("3.1.") da buna dahildir.
- **Listeler:** numaralı ve madde işaretli paragraflar, numbering.xml'den hesaplanan etiketleriyle ("1.", "a)", "-") ve düzeye göre girintili tek bir liste bloğu olur.
- **Tablolar:** Markdown tabloya çevrilir. Yatay birleşik hücre ilk hücrede kalır, dikey birleşik hücre her satırda tekrarlanır. İçerik denetimi ya da özel XML içindeki satırlar (formlardaki yinelenen bölüm) da okunur. Tek sütunlu tablo bir düzen kutusudur; içeriği akan metin olarak okunur.
- **Okunmayanlar:**
  - gizli metin (`w:vanish`; doğrudan, karakter stiliyle ya da paragraf stiliyle);
  - silinmiş revizyonlar;
  - alan kodları;
  - alternatif içeriğin yedek kopyası;
  - üst/alt bilgi, dipnot ve yorumlar.
- **Metin kutuları** çapalandıkları paragraftan sonra okunur.

### Yükleme maliyeti
Her belge yeni bir çocuk süreçte ayrıştırılıyor. Ayrıştırıcı modülü yalnız kendi türü istendiğinde yükleniyor (`app/parsers/__init__.py`). Linux'ta ölçülen yükleme süreleri (CONFIRMED):

| Tür | Önce | Sonra |
|---|---|---|
| PDF | 817 ms | 475 ms |
| TXT | ~650 ms | 250 ms |
| HTML | — | 490 ms |

## Alternatifler

- **python-docx:** numaralandırma etiketlerini ve gizli/silinmiş metni ayırmayı yine elle yapmak gerekirdi; doğrudan OOXML okumak daha az bağımlılık ve tam denetim sağlıyor.
- **Yalnız trafilatura'nın kendi temizliği:** `display:none` ve `aria-hidden`'ı atıyor ama `hidden` özniteliğini ve CSS sınıfıyla gizlenmiş metni geçiriyor (denendi); reddedildi.
- **Markdown'u token token işlemek:** bir HTML bloğunun içinde kalan Markdown paragrafının gizli olduğunu kaçırır; reddedildi.
- **Bütçe aşımında kalan kuralları atlayıp devam etmek:** gizli metin sızabilir; reddedildi.

## Sonuçlar

- **Ölçümler (CONFIRMED):** parser test imajında, `--cpus 1`, `run_child(kind, data, Limits(), "/tmp")`, betik `perf41.py`:

  | Girdi | Süre | Bellek | Sonuç |
  |---|---|---|---|
  | 25,6 MB HTML | 38,8 sn | 652 MiB | 77.033 blok |
  | 25,7 MB Markdown | 9,4 sn | 473 MiB | 94.432 blok |
  | 48,7 MiB açılan DOCX | 7,2 sn | 428 MiB | 60.001 blok |
  | 5.000 gizleme kuralı × 40.000 öğe | 2,3 sn | 161 MiB | `too_large` (bütçeden önce: 26,8 sn, 1 GiB, `internal`) |
  | 20.000 kural (gizle/göster/renk/opaklık) × 40.000 öğe, cascade | 11,3 sn | 272 MiB | 40.000 blok |
  | 16 MB, 800.000 `colspan=64` hücre | 9,3 sn | 508 MiB | 10 blok (önce: 1 GiB, `too_large`) |
  | 2 MB, 50 satır × 2.000 `colspan=64` hücre | 1,8 sn | 97 MiB | (önce: 37,2 sn, 1 GiB, `too_large`) |
  | `.x div×8 p` seçicisi, 250 derinlik | 0,1 sn | — | (memo öncesi: 30 derinlikte 38,7 sn) |

- `too_large` mesajı "boyut ya da karmaşıklık" diye genişletildi.
- Gerçek fikstürler (snapshot'lı): YTÜ mevzuat sayfası (HTML), Akademik Danışmanlık ve Sınav yönergeleri (DOCX).
