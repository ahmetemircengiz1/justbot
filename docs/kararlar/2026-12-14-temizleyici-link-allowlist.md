# Sunucu tarafı temizleyici ve link allowlist

- **Tarih:** 2026-12-14
- **Issue:** #83
- **Gereksinimler:** SEC-024, SEC-025

## Bağlam

Cevap metni widget'ta Markdown olarak gösterilecek (M6). Model ya da bir kaynak, metne şunları sokabilir:
- ham HTML;
- bir görsel (URL'si veri sızdırma kanalı);
- kaynakta olmayan bir bağlantı ya da otomatik link;
- bir referans tanımı.

Dayanak kontrolü bilinmeyen bağlantıyı zaten geri çekiyor (`ungrounded_link`). Temizleyici bunun arkasında ikinci, biçimsel katman.

## Karar

1. **Dilbilgisi.** Sunucudan yalnız şu Markdown çıkıyor:
   - kalın ve italik (`*`, `_`), listeler ve satır sonu;
   - kaynak kimlikleri (`[S1]`) ve maske belirteçleri (`[TELEFON]`);
   - izinli bağlantılar.

   Gerisi düz metin oluyor:
   - Ham HTML etiketleri ve yorumları atılıyor; etiketlerin içindeki metin kaçışlanmış düz metin olarak kalıyor.
   - Markdown görselleri tamamen siliniyor.
   - Şu karakterler ters bölüyle kaçışlanıyor: `` \ ` [ ] ( ) < > # ! | ~ = & : @ ``.
   - Bir "w"den sonraki nokta ve parçanın başındaki nokta da kaçışlanıyor. Böylece akışta ayrı temizlenen parçalar birleşince bile link, görsel, referans tanımı, otomatik link (`<…>`, GFM'nin çıplak `https://`, `www.` ve e-posta linkleri) ya da başlık oluşmuyor.
   - Yalnız `-`, `*`, `_` içeren satır (yatay çizgi ya da setext alt çizgisi) kaçışlanıyor.
   - Girinti 3 boşlukla sınırlanıyor; daha fazlası kod bloğu açardı.
2. **Bağlantı.** Hedef yalnız şu koşulların hepsini sağlarsa link olarak kalıyor:
   - küçük harfle `https://` ile başlıyor;
   - kullanıcı bilgisi, port, ters bölü ve yüzde kaçışı içermiyor;
   - host ASCII ve geçerli;
   - hedef ya sağlanan bir kaynağın URL'si (sondaki `/` farkı yok sayılıyor) ya da iletişim metnindeki bir `https` linki ya da kurumun doğrulanmış alan adlarından biri veya onun alt alan adı.

   Diğer bağlantıların yalnız metni kalıyor. Bağlantı başlığı ve `<…>` biçimi atılıyor.
3. **Nerede.** Orkestratörde:
   - Akan her `Delta` temizleniyor.
   - `Completed.text` gösterilen parçaların birleşimi; önbellek de bunu saklıyor.
   - Önbellekten dönen cevap, kayıtlı kaynakların URL'leriyle yeniden temizleniyor.

   Temizleyici idempotent, bu yüzden ikinci geçiş hiçbir şeyi değiştirmiyor.
4. **Doğrulanmış alan adları.** `LinkAllowlist` alan adlarını destekliyor, ama cevapta kullanılmıyor (Ek 2'ye bakın).

LLM çıktısı sunucuda URL, dosya yolu, SQL ya da filtre olarak kullanılmıyor. Bağlantı hedefi yalnız bilinen URL'lerle karşılaştırılıyor ve eşleşirse metne geri yazılıyor.

## Alternatifler

- **Bir Markdown ayrıştırıcısıyla (markdown-it) çözümleyip yeniden üretmek.** Backend'e yeni bağımlılık getiriyor. Akışta parça parça çalışmıyor: bir parça yarım bir yapıyı tek başına doğru okuyamaz. Reddedildi. Kaçışlama her parçada güvenli.
- **Sunucuda HTML üretmek.** İstemci zaten DOMPurify ile HTML üretecek (SEC-026). Sunucu-istemci sözleşmesi Markdown olarak kalıyor.

## Sonuçlar

- Kaçışlanmış karakterler (`10\:30`, `ali\@…`) Markdown gösteriminde aynı görünüyor. Markdown işlemeyen bir istemci ters bölüleri görür; widget Markdown işliyor.
- **Kabul edilen sınırlar:**
  - "www." olmayan çıplak alan adı ("uni.edu.tr") metin olarak kalıyor. İstemci gösterici bunu linke çevirmemeli (linkify kapalı, SEC-026).
  - Bir liste maddesinin içindeki `* ---` gibi yatay çizgi zararsız bir `<hr>` olarak kalabilir.
  - Önbellekten dönen cevapta yalnız atıf yapılan kaynakların URL'leri biliniyor. Atıf yapılmayan bir kaynağa verilen link, tekrar gösterimde düz metne dönüyor.
- **Mutasyon:** `Replace` sonrası gösterilen metnin sıfırlanması eşdeğer mutant. Bugün `Replace`'ten sonra `Completed` gelmiyor; ileride yeniden deneme eklenirse diye savunma amaçlı tutuluyor.

## Ek inceleme 1

İlk tur 4 bulgu verdi, hepsi düzeltildi.

1. **Atılan işaretleme metni birleştiriyordu.** Bunun sonucu iki açık vardı:
   - "www" ile "." birleşip link oluyordu (`www<b></b>.evil.com`);
   - doğrulayıcının ayrı gördüğü rakamlar ya da canary parçaları birleşiyordu (`0532 <i>123</i>`).

   **Karar:** temizleme iki aşama oldu.
   - `strip_markup` yapıyı sabit noktaya kadar çözüyor: yorum, HTML etiketi ve görsel atılıyor, izinsiz link açılıyor. Sekiz turda bitmezse bütün köşeli/açılı parantezler boşluğa dönüyor.
   - Doğrulayıcı sızıntı, dayanak ve kişisel veri kontrollerini bu çözülmüş metin üzerinde yapıyor.
   - Bilinmeyen link kontrolü yazılmış metinde kalıyor; kaynakta olmayan link yine cevabı geri çekiyor.
   - Kaçışlama yalnız ters bölü ekliyor, metni hiç birleştirmiyor.
2. **Yalnız HTML/SVG/MathML öğe adları etiket sayılıyor.** `<ad>.<soyad>@…` gibi yer tutucular düz metin olarak gösteriliyor.
3. **Gösterici sözleşmesi.** remark-gfm'in otomatik link eklentisi ve linkify, kaçışlanmış metni ve çıplak alan adını yine linke çeviriyor. Bu yüzden widget göstericisi otomatik link olmadan CommonMark işlemeli; M6'da widget, temizlenmiş çıktıyı kendi göstericisiyle işleyen bir testle bunu kilitleyecek (SEC-026). Sunucu tarafında sıfır genişlikli karakter eklemek reddedildi: kaynaktaki gerçek e-posta ve adresleri kopyalanamaz hale getirirdi.
4. **İzin listesi genişledi.** Kaynak metninde yazılı `https` linkleri de izinli. Dayanak kontrolü zaten bu linkleri bilinen sayıyor; kaynak metindeki başvuru formu linki tıklanabilir kalıyor.

**Sonuç:** bağlantı başlığı (`"…"`) hiç gösterilmiyor, bu yüzden içindeki bir sayı artık dayanak ihlali sayılmıyor. İlgili dayanak testi buna göre güncellendi.

## Ek inceleme 2

İkinci tur 4 bulgu verdi.

1. **İşaretlemeye gizlenen sızıntı.** Canary ya da istem dizisi bir yoruma, etiket özniteliğine ya da görsele saklanırsa atıldığı için gösterilmiyordu, ama alarm da çalmıyordu. Artık sızıntı kontrolü iki ayrı `LeakGuard` ile hem yazılmış hem gösterilecek metinde yapılıyor; her biri kendi kuyruğunu tutuyor. Gösterilecek hiçbir şey bırakmayan parça da sızıntı ve bilinmeyen link kontrolünden geçiyor.
2. **Önbellek tekrarı.** Satır, gösterilmiş ve temizlenmiş metni tutuyor. Tekrar gösterimde satırın kendi `https` linkleri izinli; geri kalanı yeniden temizleniyor, bu yüzden satırdan hiçbir etiket, görsel ya da `https` olmayan link çıkmıyor. `GUARD_VERSION` `og2` oldu; temizleyiciden önce yazılmış satırlar okunmuyor.
3. **`tel:`, `mailto:` ve `http:` linkleri** yalnız metin olarak kalıyor. SEC-025 şemayı yalnız `https` ile sınırlıyor (bilinçli). Telefon ve e-posta, linkin metni olarak değil, cevabın kendi metninde görünüyorsa okunuyor.
4. **Doğrulanmış alan adları.** Dayanak kontrolü, kaynakta olmayan her linki geri çekiyor (P2: model URL uyduramaz). Bu yüzden kurum alan adının başka bir sayfası zaten cevaba giremiyor; alan adları SEC-025'in dış sınırı, uygulanan sınır daha dar.
   - İzinli olanlar: kaynakların URL'leri, kaynak metninde ve iletişim metninde yazılı `https` linkleri.
   - Etkisiz kalan `BotProfile.link_domains` kaldırıldı. Tarama işi (M9) doğrulanmış alan adlarını getirdiğinde yeniden değerlendirilecek.

## Ek inceleme 3

Üçüncü tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Etiketlerle bölünmüş `NO_ANSWER` işareti.** `<<NO<!-- -->_ANSWER>>` gibi yazımda işaret, etiketler atılınca yeniden birleşiyordu. Artık işaret kontrolü çözülmüş metinde de yapılıyor ve böyle bir cevap geri çekiliyor.
2. **Her yazı sistemindeki harflerle URL.**
   - Yol, sorgu ve parça her yazı sisteminden harf içerebiliyor ("/duyuru/sınav-takvimi").
   - Boşluk, kontrol ve biçim karakterleri (bidi, sıfır genişlik) içeren hedef reddediliyor.
   - Karşılaştırma yüzde kodlu biçimde yapılıyor: "sınav" ile "s%C4%B1nav" aynı sayfa.
   - Kaynağın kendi URL'si büyük harfli şema yazabilir; cevaptaki hedef yazamaz.
   - Port içeren ve `http` kaynak URL'leri yine düz metin oluyor (SEC-025).

## Ek inceleme 4

Dördüncü tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Satır içi sekmeler.** Satırın içindeki sekmelerin boşluğa çevrilmesi, kaçışlama aşamasının metni ilk aşamadan farklı okumasına yol açıyordu. Böylece bir yer tutucu aralığının içindeki link izin listesine bakılmadan çıkabiliyordu. İki değişiklik yapıldı:
   - Artık yalnız girintideki sekmeler çevriliyor.
   - Kaçışlama aşaması her linki izin listesine yeniden soruyor.

   İkinci kontrol bugün eşdeğer mutant (iki aşama artık aynı metni okuyor); derinlemesine savunma olarak tutuluyor.
2. **Kontrol sırası.** Sızıntı kontrolü artık çözülmüş metindeki işaret kontrolünden önce yapılıyor. Böylece işaretle birlikte gelen bir sızıntı yine sızıntı olarak raporlanıyor.

## Ek inceleme 5

Beşinci tur 2 kullanılabilirlik bulgusu verdi.

1. **Kaynak metnindeki link.** Sonuna yapışan vurgu işaretleri, kapanan tırnak ve parantezler (`**https://…/form**`, `“…”`, `«…»`) artık linkin parçası sayılmıyor. Kaynakta yazılı form linki tıklanabilir kalıyor.
2. **Kabul edilen sınır.** Etiketinin içinde cümle sonu olan link (`[Başvuru. Form](https://…)`) cümle bölmesinde iki parçaya ayrılıyor. Her parça ayrı temizlendiği için link olmuyor; kaçışlanmış düz metin olarak görünüyor ve önbelleğe de öyle yazılıyor. Güvenli tarafta kalan bir bozulma: link hiçbir zaman denetlenmeden çıkmıyor.

   Çözümü kapalı `[`…`](` görülene kadar parçayı bekletmek. Ama bu, cümle tamponunun sınırlarını değiştiren ayrı bir iş. Nadir bir durum olduğu için M6'daki widget çıktı denetiminde ölçülecek.

## Ek inceleme 6

Altıncı tur 3 bulgu verdi; ikisi düzeltildi, biri kabul edilen sınırın tekrarı.

1. **URL karşılaştırması artık hiçbir kaçışı çözmüyor.** Yalnız ASCII dışı harfler yüzde kodlanıyor ve kaçışlar büyük harfe çevriliyor. Böylece `a%3Fb` ile `a?b`, ya da `%26` ile `&`, farklı URL olarak kalıyor. Korunan bir link artık kaynağın yazdığı URL'yi gösteriyor, modelin yazımını hiç göstermiyor (CLAUDE.md kural 7: LLM çıktısı URL olarak kullanılmaz). Bu, doğrulayıcının okuduğu metin için de geçerli. Alan adı desteği `LinkAllowlist`'ten tamamen kaldırıldı.
2. **Önbellek satırı kendi linklerini onaylamıyor.** Tekrar gösterimde izin listesi şu anki bilgilerle yeniden kuruluyor: botun iletişim metni, atıf yapılan kaynakların URL'leri ve alıntıları. Satırdaki eski ya da kaldırılmış bir link düz metin oluyor. Kaynak metninde olup alıntıda olmayan bir link de tekrar gösterimde metin oluyor (bilinçli).
3. **Bölünen link etiketi:** Ek 5'te kabul edilmiş sınır.

Derin property testi ayrıca bir kenar durum buldu: parçalara bölünmüş girinti birleşince kod bloğu açabiliyordu. Bir parçanın yalnız boşluktan oluşan son satırı artık atılıyor.

## Ek inceleme 7

Yedinci tur 3 bulgu verdi.

1. **Link olamayan adres artık kaybolmuyor.** `mailto:` ve `http:` hedefi linkin etiketinden sonra düz metin olarak gösteriliyor ("Yazın (oidb@uni.edu.tr)"). Bu metin kontrollerden de geçiyor: kaynakta olmayan bir e-posta maskeleniyor.
   - `tel:` numarası yalnız etikette kalıyor. Hedef olarak yazılmış hali ayrı bir sayı gibi okunuyor; dayanak kontrolü ise telefonu yalnız link olarak eşleştiriyor.
   - Diğer şemalar (`javascript:`, `data:`) tamamen atılıyor.
2. **Ret metni ve atıflar (istemci sözleşmesi).** Şunlar düz metin olarak tanımlı (`Refusal`: "the client renders them as text, never as markup") ve temizleyiciden geçmiyor:
   - `Refused` ve `Replace` içindeki ret metni, iletişim bilgisi, öneri başlıkları ve alıntılar;
   - atıfların `title` ve `snippet` alanları.

   M6'da widget bunları yalnız `textContent` ile yazacak, Markdown göstericisine vermeyecek. Widget testi bunu kilitleyecek (SEC-026).

## Ek inceleme 8 ve kapanış

Sekizinci turun 3 bulgusunun hepsi güvenli tarafta kalan link kayıpları. Hiçbirinde link denetlenmeden çıkmıyor, yalnız tıklanabilirliği kayboluyor. İnceleme turları artık bu tür kenar durumlarda dönüyor. Bu yüzden #81'deki pratik istisna uygulandı: sınırlar burada kayda geçiyor ve iş kapanıyor.

**Kabul edilen sınırlar.** Aşağıdaki durumların hepsinde link yalnız etiketiyle gösteriliyor:
1. **Yazım farkı.** Dayanak kontrolü linkleri şema ve `www.` farkını yok sayarak tanıyor; izin listesi ise kaynağın tam `https://` URL'sini istiyor. Farklı yazılmış bir link etiketine dönüyor.
2. **Önbellekten tekrar gösterim.** İzin listesi yalnız atıf yapılan kaynakların URL'lerinden ve alıntılarından kuruluyor (Ek 6). Alıntı dışındaki ya da atıf yapılmayan kaynaktaki link etiketine dönüyor.
3. **Cümle sonu içeren etiket.** Cümle tamponu linki iki parçaya bölüyor; parçalar kaçışlanmış metin olarak görünüyor (Ek 5).

Üçünün çözümü de M6'da widget çıktısı uçtan uca denetlenirken birlikte ele alınacak: linkleri kaynağın normalize edilmiş biçimiyle eşleştirmek, önbellek satırına çözülmüş link kümesini yazmak (şema değişikliği) ve açık bir `[`…`](` görüldüğünde parçayı bekletmek.
