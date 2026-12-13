# Cümle tamponlu akış ve deterministik dayanak kontrolü

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 03 §10–11; RAG-094, RAG-100…103; P2; issue #65

## Bağlam

Model çıktısı kullanıcıya gösterilmeden önce cümle cümle doğrulanmalı. Uydurma kaynak kimliği ya da kaynakta olmayan bir tarih veya sayı görülürse cevap geri çekilmeli. Kontrol LLM'siz ve deterministik olmalı.

## Karar

- **Cümle sınırı** (`split_sentences`):
  - Satır sonu; ya da `. ! ? …` (arkasında kapanış tırnağı/parantez/vurgu olabilir) ve ardından boşluk.
  - Sondaki nokta, ardından ne geleceği bilinmeden sınır sayılmıyor; böylece noktadan sonra gelen atıf (`… günüdür. [S1]`) kendi cümlesinde kalıyor.
  - Sınır sayılmayanlar: kısaltmalar (`Prof.`, `Dr.`, `vb.`, `md.` …), tek harfli baş harfler (`A.`), sıra sayıları (`3. sınıf`; arkasından küçük harf gelirse), ondalıklar (`2.5`).
  - Sınır işareti olmadan 1200 karakteri geçen metin bir boşlukta bırakılıyor; tampon sınırlı kalıyor.
  - Cümleler arasındaki boşluk bir sonraki cümleyle birlikte gönderiliyor.
- **Atıf (RAG-100):**
  - `[S1]`, `[S1, S2]` ve not taşıyan `[S1, duyuru 10.08.2026]` biçimleri tanınıyor.
  - Bilinmeyen kimlik ihlal.
  - Cevabın tamamında en az bir geçerli atıf yoksa ihlal.
- **Sayısal dayanak (RAG-101):**
  - Tarih, saat ve sayı ifadeleri normalize ediliyor. Tarih biçimleri: `10.08.2026`, `10/08/26`, `2026-08-10`, `10 Ağustos 2026`, `10 Ağustos'a`, `August 10`. Saat: `14:30` / `14.30`. Sayılar: `1.500`, `1,5`, `%20`.
  - Her ifade bir kez okunuyor: bir tarih ayrıca üç sayı sayılmıyor.
  - İfade, cümlenin atıf verdiği kaynaklarda (atıf yoksa herhangi bir kaynakta) geçmeli. Kaynak metnine başlık, bölüm başlığı, madde no ve yayım tarihi de dahil.
  - Bilerek kabul edilen esneklikler:
    - `1.500` hem 1500 hem 1,5 sayılıyor: Türkçe ve İngilizce yazım birbirini tutsun diye.
    - Yılsız `22 Ağustos`, aynı gün ve ayı taşıyan kaynak tarihiyle eşleşiyor.
    - Tek başına bir yıl ya da gün, kaynaktaki bir tarihin parçasıyla eşleşebiliyor.

    Bunların hiçbiri kaynakta olmayan bir değeri geçirmiyor; yalnızca aynı değerin farklı yazımlarını tanıyor.
  - Numaralı liste işaretleri (`1.` satır başında) ve kaynak kimlikleri sayı sayılmıyor. Sözle yazılmış sayılar ("yirmi") kontrol edilmiyor (AÇIK).
- **İhlal (RAG-102):**
  - İhlalli cümle hiç gösterilmiyor. `Replace` olayı daha önce gösterilenleri geri çekiyor ve güvenli reti ("kaynaklarıma dayanan güvenilir bir cevap oluşturamadım") ilgili kaynak başlıklarıyla birlikte koyuyor; sebep `grounding_failed`.
  - Bundan sonra gelen model metni yok sayılıyor.
- **`<<NO_ANSWER>>`:** işaret modelin ham metninde aranıyor, entity'leri geri çevrilmiş metinde değil; işareti alıntılayan bir kaynak rete zorlayamıyor.
  - Cevabın başındaysa (ilk cümle) hiçbir şey gösterilmeden `model_no_answer` ile ret. İşaretin sınır işareti yok, bu yüzden tamamlanana kadar zaten bekleniyor.
  - Cevabın sonundaysa gösterilen her şey geri çekiliyor.
  - Ortadaki bir cümlede geçmesi ret sayılmıyor.
  - Satır başındaki `1.` gibi liste işaretleri cümle sınırı değil.
- **Sağlayıcı güvenlik durdurması** (`finish_reason=blocked`): gösterilen metin geri çekiliyor, güvenli ret gösteriliyor; sebep `output_guard`. Kendi çıktı muhafızımız (canary, n-gram) M5'te aynı noktaya, cümle bırakılmadan önceye bağlanacak.
- **Kesilen cevap** (`max_tokens`): son parça da kontrol ediliyor; cevap `truncated` işaretiyle tamamlanıyor.
- **Atıflar (RAG-103):** `{id, title, article_no, page, date, url, snippet}`. Snippet chunk metninden, tek satır, en çok 300 karakter, kelime sınırında `…` ile kesiliyor. URL `safe_url`'den geçiyor; tarih kurum saat diliminde.
- **Metin:** gösterilen ve kontrol edilen metin, modelin kopyaladığı entity'leri geri çevrilmiş metin (`unescape_model_text`). Düz metin ve sınırlı Markdown olarak gösteriliyor, HTML olarak değil.

## Alternatifler

- **LLM ile doğrulama (NLI):** P2'nin deterministik kontrol şartına ve gecikme bütçesine uymuyor. Anlamsal dayanak M8 değerlendirmesinde ölçülüyor.
- **Cümlesiz, belirteç belirteç gösterim:** doğrulanmamış metni gösterirdi (RAG-094 izin vermiyor).
- **Sayıları yalnız tek yazımla eşlemek:** doğru cevapları yanlış reddederdi (Türkçe binlik noktası).

## Sonuçlar

- Yanlış ret oranı ve sözle yazılmış sayılar M8 dev golden set'inde ölçülecek.
- Orkestratör (#68) olayları SSE'ye çevirecek ve sebebi ize yazacak.

## Ek (inceleme 1)

- **Kaynak tarafı modelin gördüğüyle aynı okunuyor:** kontrol ve biçim karakterleri (yumuşak tire, sıfır genişlikli boşluk) atılıyor; yayım tarihi prompt'taki gün (kurum saat dilimi, saat dilimsiz değer UTC). Cevap cümlesi de aynı süzgeçten geçiyor.
- **Gün aralığı** (`15-19 Eylül 2026`) iki ucunu da tarih olarak veriyor; aradaki günler sayılmıyor.
- **Yıl yalnız ayın hemen ardından** okunuyor (`15 Ağustos 2026'da`). `15 Ağustos'ta 2100 TL`'deki 2100 bir tutar.
- **`12.10`** saat, ondalık ya da gün.ay olabilir; üç okuma da kaynaktaki karşılığıyla eşleşebiliyor (`12 Ekim` ↔ `12.10`).
- **Telefon/numara grupları** (`(0312) 210 50 00`) tek bir rakam dizisi olarak da okunuyor; farklı gruplanmış aynı rakamlar eşleşiyor. Her grup tek başına da kaynakta varsa geçiyor.
- **Atıf:**
  - `[S1-S3]` aralığı kabul ediliyor (en çok 20). Ters ya da çok büyük aralıkta yalnız uçlar alınıyor.
  - Köşeli parantez dışındaki `S1` gibi kimlikler sayı sayılmıyor.
- **Liste işaretleri:**
  - Satır başında vurgulu işaretler (`**1.**`) de sayılmıyor ve cümle sınırı değil.
  - Satır içi numaralandırma ("Belgeler: 1. Kimlik 2. Diploma") cümle bölücü tarafından cümle sonu olarak okunuyor; numaralar kaynakta yoksa ret. Bilerek kabul edildi (yanlış ret, uydurma değil). Cümle sonundaki sayıyı atmak gerçek bir sayıyı denetimsiz bırakırdı.
- **İşaret:** cevap boş satırla başlasa da `<<NO_ANSWER>>` hiç gösterilmiyor.

## Ek (inceleme 2)

- **Yıl mı, tutar mı:** ayın ardındaki dört haneli sayı ancak 1900–2200 arasındaysa ve ardından birim (`TL`, `₺`, `kişi`, `AKTS`…) gelmiyorsa yıl sayılıyor. Aksi halde tarih yılsız okunuyor (ay yine denetleniyor), sayı ayrıca sayı olarak denetleniyor.
- **Saat ve ondalıktan gün.ay:** `14.05` kaynağı yalnız gün ve ayı (14 Mayıs) doğruluyor; yıllı bir tarihi (`14 Mayıs 2027`) doğrulamıyor.
- **Modelin gördüğü kaynak:** başlık, bölüm ve madde prompt'taki gibi kısaltılmış; `url` özniteliği de kaynak metnine dahil (modelin kopyaladığı bağlantıdaki rakamlar).
- **Kapanmayan `[`:** atıf için en çok 100 karakter ya da satır sonuna kadar bekleniyor; sonra sıradan metin.
- **Gösterilen = denetlenen:** kontrol ve biçim karakterleri (bidi, sıfır genişlik) gösterilen metinden de atılıyor. Ters çevrilmiş rakamlar gösterilemiyor.
- **Numara grupları:** ilk grup 3–4 hane, 1–3 grup daha, toplam en az 7 hane. Daha kısa gruplar (`300 50`) ayrı sayılar.
- **İngilizce biçimler:** eğik çizgili tarih iki türlü okunabiliyor (gün/ay ya da ay/gün); okumalardan biri kaynaktaysa geçiyor. `2 p.m.`, `10:30 am` 24 saate çevriliyor.
- **`other` bitişi:** sağlayıcı cevabı bilinmeyen bir nedenle durdurduysa cevap `truncated` işaretli.

## Ek (inceleme 3)

- **Sayı yazım geleneği:**
  - Her kaynak kendi geleneğiyle okunuyor. Metninde Türkçe harf varsa Türkçe (`1.500` = 1500, `1,5` = 1,5), yoksa İngilizce. Cevap kendi diliyle okunuyor.
  - `1.500` artık hem 1500 hem 1,5 sayılmıyor; daha önceki "iki okuma" esnekliği kaldırıldı.
  - Kaynaktan harfi harfine kopyalanmış sayı her zaman eşleşiyor.
- **Eğik çizgili tarih:**
  - Kaynakta gün önce okunuyor; gün önce imkânsızsa (`04/13/2026`) ay önce.
  - Cevapta ay önce okuma yalnız İngilizce cevapta seçenek.
- **Yılsız kaynak tarihi**, cevaptaki yılı ancak aynı kaynak o yılı başka yerde söylüyorsa (`2026-2027 Güz`) doğruluyor; uydurma yıl geçmiyor. `saat`/`gün` birim sayılmıyor (`15 Ağustos 2027 saat 17.00`'deki 2027 yıl).
- **Bilinmeyen kaynak kimliği** cümlenin herhangi bir yerinde (`[S9 madde 4]`, `S9'a göre`, `(S9)`) ret sebebi.
- **İngilizce ay adları** yalnız büyük harfle tarih (`18 may apply` tarih değil); Türkçe adlar küçük harfle de tarih.
- **Alt satırdaki atıf** (`…TL'dir.\n[S1]`) önceki cümleye ait.
- **Ret önerileri** prompt sırasıyla değil, sıralama (rerank) sırasıyla; orkestratör `ranked` veriyor.
- **Atıf başlığı ve madde numarası** kontrol ve biçim karakterlerinden arındırılıyor.

## Ek (inceleme 4)

- **Bilinmeyen kimlik denetimi** yalnız köşeli parantez içindeki S-kimliklerine bakıyor (`[S9 madde 4]`, `[bkz. S9]`). Düz metindeki `S101 dersliği` bir derslik, kaynak değil. İnceleme 3'teki `S9'a göre` biçimi bu yüzden denetlenmiyor; prompt atıfı köşeli parantezle istiyor.
- **Türkçe harfi olmayan kaynak** (ASCII yazılmış Türkçe) "belirsiz" geleneğe düşüyor: tek üç haneli grup iki okumayı da tutuyor. Türkçe harfli kaynak Türkçe okunuyor.
- **Yılsız tarihe yıl** yalnız aynı kaynağın kendi yılından (tarihleri, sayıları, `2026-2027` gibi koşuları) geliyor; başka kaynağın yılı bağlanmıyor.
- **Atıf notu** virgülden sonra olduğu gibi boşluktan sonra da gelebiliyor (`[S1 madde 4]`, `[S1 s. 3]`); kimlikler boşlukla da ayrılabiliyor (`[S2 S3]`).
- **Kısaltma sayılan sözcükler:** sıradan İngilizce sözcük olan kısaltmalar (`no`, `as`, `st`, `ms`, tek harf) ancak büyük harfle ya da ardından rakam gelirse kısaltma; "The answer is no." cümle sonu.

## Ek (inceleme 5)

- **Liste işareti** yalnız gerçek satır başında atlanıyor; satır ortasında "45." ile başlayan cümlenin sayısı denetleniyor.
- **Atıf köşeli parantezi:** parantezdeki her S-kimliği atıf sayılıyor (`[S1 ve S2]`). Bitiş işaretinden sonra yan yana gelen parantezler (`[S1][S2]`, `[S1], [S2]`) cümleye ait.
- **Telefon ve referans numarası:**
  - Yalnız bütün olarak ya da kaynaktaki bir numaranın bitişik parçası olarak doğrulanıyor. Dağınık gruplar ("50", "00") artık yetmiyor.
  - İstisna: yalnız yıllardan oluşan dizi ("2028 2026 2027") bir liste; her yıl tek tek aranıyor.
  - Cümle sonundaki nokta numaranın son grubunu kesmiyor.
- **Yılsız tarihe yıl** yalnız kaynağın açıkça yıl dediği yerlerden geliyor: tarihleri, yıl aralıkları (`2026-2027`) ve yıl sözcükleri (`2026 yılı`, `Güz`, `academic year`). Tutarlar ("2000 TL") yıl sayılmıyor.
- **Para simgeleri** (`$`, `₺`, `€`) birim olarak tanınıyor; ay adından sonraki tutar yıl sayılmıyor.
- **İki haneli yıl** 50'de dönüyor: `98` → 1998, `26` → 2026.

## Ek (inceleme 6)

- **Saat:** cevaptaki saat yalnız kaynaktaki saatle (ya da "12.10" gibi bir gün-ay okumasıyla) doğrulanıyor. "10:00" artık kaynaktaki "10 gün"ün 10'u ile eşleşmiyor.
- **Gün-ay okuması** yalnız iki haneli çiftlerde ("12.10", "02.05"). "2.5 saat" ya da "1.5 kredi" tarih sayılmıyor; tarih de onları doğrulamıyor.
- **Tireli çift aralıktır:** "1500-2000" iki ayrı sayı, telefon numarası değil.
- **Markdown başlığı ve alıntıdaki sıra numarası** ("## 7. Belgeler", "> 3. Not") liste işareti sayılıyor.
- **Atıftaki sayfa notu** ("[S1, s. 3]") olgu değil; atıf chunk'ın kendi sayfasını gösteriyor. Madde numarası olgu olarak kalıyor.

## Ek (inceleme 7)

- **Geri izleme (ReDoS) kapandı:** atıf regex'inde kimlik ayırıcısı artık tek anlamlı (virgül/noktalı virgül ya da yalnız boşluk). Model çıktısındaki uzun kimlik dizisi ("[S1 S1 … [x") doğrusal sürede eşleşiyor; zaman testiyle kilitlendi. Kimliksiz bitişik yazım ("S1S2") artık atıf değil.
- **Küçük harfli ve sıfırlı atıf** ("[s1]", "[S01]") atıf sayılıyor.
- **Ondalık saat okuması:** İngilizce cevaptaki "2.50" kaynaktaki "2,50" ile doğrulanıyor. Tam saat ("10.00") çıplak sayıyla yine eşleşmiyor.
- **Sayı geleneği:** Türkçe harfli ama çoğu İngilizce sözcük olan kaynak (Türk kurum adı geçen İngilizce metin) "belirsiz" sayılıyor ve iki okumayı da tutuyor.
- **Nokta-harf kısaltmaları** ("a.m.", "p.m.", "Ph.D.", "e.g.") ardından büyük harfli sözcük gelmedikçe cümle sonu değil.
- **Tampon sınırı:**
  - Boşluksuz uzun metin, sınırın iki katında zorla bırakılıyor; tampon ve her `feed` çağrısının taraması sınırlı.
  - Kısaltma için geriye bakış 16 karakterle sınırlı.

## Ek (inceleme 8)

- **Tarih ve saat parçaları sayı değil:**
  - Kaynaktaki tarihin günü ve ayı, saatin saati ve dakikası artık çıplak sayıyı doğrulamıyor. "15 Eylül" "15 TL"yi, "10:30" "30 dakika"yı, "10:00" "10 gün"ü geçirmiyor.
  - Tarihin yılı sayı olarak kalıyor ("2026 yılında").
  - Dakikası sıfır olmayan saatin ondalık okuması da kalıyor ("2.50" ↔ "2,50").

## Ek (inceleme 9)

- **Köşeli parantez dışındaki atıf biçimleri** de bilinmeyen kimlik denetiminde: "(S9)", "(S1, S2)", "S9'a göre", "according to S9". Düz metindeki "S101 dersliği" yine derslik. Dört haneli kimlik ("[S1000]") her zaman bilinmeyen kaynak; hiçbir prompt o kadar kaynak taşımaz. (İnceleme 4'teki yalnız köşeli parantez kuralını daraltır.)
- **İşaretçi cevabın ortasında da geçerli:** modelin kendi metnindeki `<<NO_ANSWER>>` nerede olursa olsun cevabı `model_no_answer` retle değiştiriyor ve asla gösterilmiyor. Kaynaklar modele entity olarak ulaştığından, alıntılanan işaretçi bunu tetikleyemiyor (test). Eski "yalnız baş ve sonda" davranışı bununla değişti.

## Ek (inceleme 10)

- **Ay adından sonra Türkçe hâl eki** ("15 Ağustosta", "1 Ekimden") ve İngilizce sıra eki ("15th of August", "October 1st") tarih olarak okunuyor. Büyük harfli "Juniors" gibi sözcükler ay sayılmıyor.
- **Düz metindeki S-numarası olgu:** "S205 salonunda" denetleniyor. Kimlikler yalnız atıf yerlerinden (köşeli parantez, "(S9)", "S9'a göre") siliniyor. Bu, inceleme 4'teki "derslik kodu atlanır" davranışını sıkılaştırır: kod artık kaynakta olmalı.
- **Telefon numarası** bütün olarak ya da yalnız grup sınırından sona kadar yerel kısmıyla ("210 50 00") doğrulanıyor. Kesik numara ("0312 210 50") geçmiyor.
- **Kaynakta zaman bağlamı olmayan "$10.00" / "3.00"** tutar olarak da okunuyor. "saat 10.00'da" yine yalnız saat.
- **Kısa yıl aralığı** ("2026-27") 2027'yi de bildiriyor.
- **Satır başındaki sıra sayısı:** ardından küçük harfli sözcük gelen "3. katta" sıra sayısı; olgu olarak denetleniyor. Liste işareti yalnız büyük harf, rakam ya da işaretten önce.
- **Kesilmiş cevap** (max_tokens/other): cümle ortasında kalan son parça ne gösteriliyor ne denetleniyor. Bitmiş son cümle yine denetleniyor.
- **İngilizce ya da belirsiz kaynakta eğik çizgili tarih** iki okumayı da tutuyor; Türkçe kaynak gün önce kalıyor.
- Mutasyon: nottaki kimliklerin açıkça silinmesi eşdeğer (sayfa notu deseni "S3"ü de siliyor); açıklık için kod korunuyor.

## Ek (inceleme 11)

- **Belirsiz gelenekli kaynakta virgül** de iki okumayı tutuyor ("2,500" → 2,5 ve 2500).
- **Kesilmiş cevapta son parça** yalnız atıf ya da satır sonuyla bitiyorsa kalıyor; "Harç ücreti 1." (1.500'ün kesiği) düşüyor.
- **Konuşma dilindeki saat ve tarih:** "saat 9'da" saat (9:00), "Ağustos'un 15'i" tarih olarak okunuyor.
- **Modelin kendi metnindeki `<<`** her zaman işaretçi girişimi sayılıyor ve cevap `model_no_answer` ile çekiliyor. Satırlara bölünmüş işaretçi ("<<NO" / "ANSWER>>") ilk yarısında yakalanıyor. Kaynaklar modele entity olarak geldiği için meşru bir `<<` yok.
- **Uzun cümlenin zorla bölünmesi** bir olguyu ("15 Ağustos") ortadan bölmüyor: rakam yanındaki boşluk atlanıyor. 2 katta rakam dışı bir yerden, 3 katta her yerden bölünüyor.
- **Çıplak atıf biçimleri** yalnız iki haneli kimliklerde ("S9'a göre"). "S205'e göre" bir ders ya da derslik kodu ve olgu olarak denetleniyor.
- **Atıf özetinde** satır sonu ve sekme boşluk oluyor; sözcükler yapışmıyor.
- **Kabul edilen, düzeltilmeyen iki bulgu:**
  - **Boşluksuz virgüllü liste** ("1,2 ve 3. maddeler"): ondalık sayı olarak okunmaya devam ediyor. Parçaları ayrı sayı saymak, ondalık bir cevabın ilgisiz tam sayılarla doğrulanmasına yol açardı (P2). Bedeli nadir bir yanlış ret.
  - **Sayfa numarası:** prompt sayfa numarasını göstermiyor (`render_source`). Cevaptaki sayfa numarası modelin uydurmasıdır ve reddedilmesi doğru. Atıf notundaki sayfa notu (inceleme 6) yine olgu değil.

## Ek (inceleme 12)

- **Yalnız işaretçi başlangıcı** cevabı çekiyor: satır sonunda kalan "<<", "<<NO", "<<NO_ANS" gibi. "cout << x" sıradan metin.
- **Kesilmiş cevabın sonundaki boşluklar** atılıyor; arkalarındaki kesik parça gizlenemiyor.
- **Kısaltmanın noktasından hemen sonra atıf** geliyorsa ("2 p.m. [S1]", "vb. [S1]") cümle orada bitiyor. Böylece iki cümlenin kaynakları birleşmiyor.
- **Yılsız tarih**, kaynağın belirsiz eğik çizgili tarihinin yılını da alıyor.
- **Zorla bölme** açık bir atıf parantezinin içinde yapılmıyor ("[S1, madde 4]" bütün kalıyor). 3 kat sınırında ise her durumda bölünüyor.

## Ek (inceleme 13)

- **Noktaya bitişik atıf** ("başlar.[S1] Harç...") cümleyi orada bitiriyor. Böylece iki cümlenin kaynakları birleşmiyor. Atıf olmayan bitişik köşeli parantez ("3.[1]") sınır değil.
- **Çıplak atıf biçimleri** ("(S2)", "S2'ye göre", "[kaynak: S2]") artık gerçek atıf sayılıyor. Cümle o kaynağa karşı denetleniyor ve kaynak atıf listesine giriyor. Önceden bu biçimler yalnız bilinmeyen kimlik denetiminde kullanılıyordu.
- **İşaretçi başlangıcı daha sıkı:** kuyruk en az "NO" ile başlamalı. Yalın "<<" ancak kendi satırında tek başınaysa sayılıyor. "x << n" ya da satır sonundaki "x <<" metin.
- **İki anlamlı ay sözcükleri:** küçük harfli "aralık" ("1-5 aralıkta") ve İngilizce "May" ya tarih ya da düz gün sayıları olarak doğrulanabiliyor. Büyük harfli "Aralık" tarih olarak kalıyor.
- **Reddedilen bulgu:** entity biçimli işaretçi ("&lt;&lt;NO_ANSWER&gt;&gt;"). Entity'ler modele yalnız kaynak metni içinde ulaşıyor; bu biçim bir alıntı. Bir belgenin cevapları zorla geri çektirebilmesi (inceleme 9 kararı) daha büyük risk. Bu nedenle kaynağın metni olarak gösteriliyor.

## Ek (inceleme 14)

- **İki anlamlı ay sözcüğü yılla yazılmışsa** ("May 5, 2027", "5 aralık 2027") kesin tarih; düz sayıya düşmüyor.
- **Bir yıl grubu içeren dizi** ("150 2026-2027") telefon numarası değil; sayılar tek tek okunuyor.
- **Kaynağın iki anlamlı ve belirsiz tarihleri** kaynağın yıllarını alıyor.
- **Türkçe hâl ekli birimler** ("2000 kişiye", "30 kredilik") tutar; tarihin yılı sayılmıyor.
- **Aralıkta yayımlanan kaynakta** yılsız "15 Ocak" sonraki yılı da alabiliyor. Bu ek yıl yalnız bağlama için; olgu sayılmıyor.
- **Atıf notundaki sayfa** ("[S1, s12]", "[S1, S. 12]") kaynak kimliği değil. İlk kimlikten sonra yalnız büyük "S" yeni kimlik başlatıyor.

## Ek (inceleme 15)

- **Liste numarası yalnız sırasındaysa olgu sayılmıyor:** 1 ya da bir önceki maddenin bir fazlası. "25. Ağustos'ta" veya "**99.** Gün" sırasız olduğu için denetleniyor. Sırasız numaralı başlık ("## 7. Belgeler") da denetleniyor. Bedeli nadir bir yanlış ret.
- **Satır başı bilgisi** akış parçalarından bağımsız: tampon satır ortasında başlıyorsa "20." liste işareti sayılmıyor. Akış ve önbellek tekrarı aynı kararı veriyor.
- **İngilizce ay kısaltmaları** ("Aug.", "Sept.") ve "approx", "sn" kısaltma sayılıyor; "Aug. 10" tarih.
- **Ay önce yazılan aralık** ("October 1-5, 2026", "Oct. 1-5") ve sözlü aralık ("1 ile 5 Ekim") iki tarih.
- **Sözlü saat aralığı** ("saat 9'dan 17'ye", "saat 9-17", "saat 9 ile 17") iki tam saat.
- **Model metni NFC'ye çevriliyor** (kaynaklar gibi). Ayrışık harfli "Ağustos" tanınıyor; gösterilen metin de NFC.

## Ek (inceleme 16)

- **Gevşek okuma daraltıldı:**
  - Küçük harfli "aralık" yalnız aralık biçiminde ("1-5 aralıkta") gevşek; tek gün ("15 aralıkta") kesin tarih.
  - "May" yalnız cümle başında gevşek; "is May 5" kesin tarih.
- **Kaynaktaki saat ya da tutar** ("saat 12.10'da", "15.08 TL") yazılı bir tarihi ("12 Ekim") doğrulamıyor. Yalnız saat ya da tutar bağlamı dışındaki "24.10" gerçek gün-ay sayılıyor.
- **Cevaptaki kısa yıl aralığı** ("2026-27") 2026 ve 2027 olarak denetleniyor; 27 olarak değil.
- **Birimden önceki "10.00 TL"** saat değil, tutar.
- **Etiketten sonraki sözlü aralık** ("Madde 4 ve 5 Ekim") aralık değil: madde numarası ve tarih.
- **Markdown bağlantı metni** ("[S205 dersliği](...)") atıf değil; içindeki sayı olgu.
- **Reddedilen bulgu (kısmen):** "saat" sözcüğü olmadan yazılan çıplak saat ("9-17 arası") kaynaktaki "09:00-17:00" ile doğrulanmıyor. Tam saatin çıplak sayı olarak havuza girmesi "9 gün" gibi bir sayıyı da doğrulardı; saat ile sayıyı ayrı tutma kararı korunuyor. "saat 9-17" kabul ediliyor.

## Ek (inceleme 17)

- **Saatin ondalık ya da gün-ay okuması** yalnız cevapta zaman bağlamı olmadan noktayla yazılmış bir saat için geçerli. "saat 14:30'da" ya da "14:30" bir fiyatla ("14,30 TL") doğrulanamıyor; "12.10'da" ise tarih de olabilir.
- **İşaretçi denetimi görünür metinde** yapılıyor: gizli karakter ("<<NO\u200b_ANSWER>>") işaretçiyi saklayamıyor.
- **İşaretçi başlangıcı gibi biten satır** ("<<", "<<NO", "<< no") bekletiliyor ve sonraki satırla birlikte değerlendiriliyor. Birleşince işaretçi oluşursa cevap çekiliyor. Oluşmazsa ("cout << no") metin olarak gösteriliyor. Bu, inceleme 12-13'teki "başlangıç görülünce çek" kuralının yerini alıyor.
- **Boşlukla gruplanmış sayı** ("1 500", NBSP ya da ince boşlukla) tek sayı. Kaynaktaki ayrı 1 ve 500 bunu doğrulamıyor.
- **Atıf notundaki sayfa** yalnız notun virgülle ayrılmış tam bir parçasıysa siliniyor. "p 999 TL ek ücret" denetleniyor.
- **"saat 14."** cümle sonunda da saat.
- **Para simgesinden sonraki "$10.00"** tutar.
- **Akış maliyeti doğrusal:** bölme işlemi kaldığı yerden sürüyor, tamponu her parçada baştan taramıyor. Rakam dizisiyle yapılan işlemci tüketimi (DoS) kapandı.
- Mutasyon: finish()'teki görünür metin denetimi eşdeğer (son cümle zaten _release'te görünür metinle denetleniyor); savunma olarak korunuyor.

## Ek (inceleme 18)

- **Telefon numarasının grupları** tek başına olgu değil. "(0312) 210 50 00" içindeki 210 bir tutarı doğrulamıyor.
- **Zorla bölme** tamponun son karakteri boşluksa sonraki karakteri bekliyor. Bölme yeri akış parçalarından bağımsız.
- **Türkçe harfsiz kaynak:** Türkçe sözcüklerden ("olarak", "ucreti", "belirlenmistir") Türkçe olduğu anlaşılırsa Türkçe gelenekle okunuyor. "1.500" yalnız 1500, "04/03/2026" yalnız 4 Mart.
- **Atıf notunda yalnız atıf kimliği** konumuyla siliniyor; "form PS1500" bozulmuyor.
- **Kesilmiş cevapta bekletilen işaretçi başlangıcı** ("<<NO") gösterilmiyor.

## Ek (inceleme 19)

- **İçinde vurgu, kaçış ya da satır sonu olan işaretçi** ("<<**NO_ANSWER**>>", "<<NO_\nANSWER>>") da işaretçi; gösterilmiyor.
- **Uzunluk yüzünden kesilen parça** (bitiş işareti, atıf ya da satır sonu yok) bekletiliyor ve cümlenin geri kalanıyla, atıfıyla birlikte denetleniyor. 4 × MAX_SENTENCE_CHARS'ı aşan bitişsiz metin reddediliyor.
- **Bağlantıdaki rakamlar olgu değil:** kaynak URL'si olgu metnine girmiyor. Cevaptaki bağlantı da olgu sayılmıyor.
- **Not ve düz parantezde kimlik** yalnız iki haneli ("[S1 ve S3]"). "[S1, salon S205]" içindeki S205 bir derslik kodu, yani olgu.
- **Kesilmiş cevapta bekletilen her şey** (işaretçi başlangıcı ya da uzun parça) atılıyor.
- Mutasyon: finish()'teki sıkıştırılmış işaretçi denetimi eşdeğer (son cümle _release'te aynı denetimden geçiyor); savunma olarak korunuyor.

## Ek (inceleme 20)

- **Çıplak atıf kimliği** en çok üç haneyle okunuyor. Çok uzun bir rakam dizisi int() sınırını aşıp doğrulayıcıyı çökertemiyor.
- **Kesilmiş cevapta bekletilen parça varsa** tampondaki devamı da atılıyor. Uzun bir cümlenin yalnız ikinci yarısı gösterilemiyor.

## Ek (inceleme 21)

- **Gün olmadan anılan ay** ("Eylül 2026'da", "eylül ayında", "in September") olgu; kaynaklarda o ay geçmeli. Ay adı büyük harfle ya da "ay" sözcüğünden önce yazılmış olmalı. "may" ve "ekim" (ekin) gibi sözcükler ay sayılmıyor.
- **Sözle yazılan sayılar olgu.** Türkçe cevapta Türkçe sözcükler ("on beş", "iki bin"), İngilizce cevapta İngilizce sözcükler ("seven", "twenty-five") okunuyor; kaynaklarda ikisi de. Tek başına "bir" ve "one" artikel olarak da kullanıldığı için sayılmıyor.
- **Bağlantı ve e-posta adresi** cevapta bir kaynakta (metninde ya da URL'sinde) veya iletişim bilgisinde geçmeli; uydurma bağlantı "ungrounded_link" ile reddediliyor. Kaynaktaki bağlantının baştan kısaltılmış hâli (yalnız alan adı) kabul. Şemasız yazılan bağlantılar ("uni.edu.tr/duyuru/1500") da bağlantı; rakamları olgu sayılmıyor.
- **Kaynakta belirsiz eğik çizgili tarih** ("04/03/2026", İngilizce ya da belirsiz kaynak) iki okumadan hiçbirini doğrulamıyor; yalnız aynı yazılış ("04/03/2026") geçiyor. Bu, inceleme 10'daki "iki okumayı da tut" kararının yerini alıyor: o karar yanlış okumanın da geçmesine izin veriyordu.
- **Kaynakta boşlukla ayrılmış sayı çifti** ("Madde 5 120 gün") parçalarını da tutuyor. Cevapta ise yalnız birleşik okuma geçerli (inceleme 17).
- Havuz birleştirme genel bir `absorb` yöntemine taşındı; yeni alan unutulamıyor.

## Ek (inceleme 22)

- **Tek sözcüklü sayı** yalnız kendi dilinden bir birimden önce sayılıyor ("yedi gün", "seven days"). "yüz yüze", "yemek yedi", İngilizce "on Monday" ve "on time" sayı değil. Çok sözcüklü bileşikler ("on beş") her zaman sayı.
- **Protokolsüz ya da göreli bağlantı hedefleri** ("//phish.com/login", "(/basvuru/login)", "\\\\host") da denetleniyor. Her Markdown bağlantı hedefi bilinen bağlantılardan biri olmalı.

## Ek (inceleme 23)

- **Dil karıştıran sayı öbeği** ("twenty-five on") tek dilli parçalarıyla okunuyor: 25 denetleniyor, öbek atlanmıyor.
- **Yayım tarihinden sonraki yıl** yalnız yayım ayından önceki aylar için bağlanıyor: Aralık duyurusundaki "15 Ocak" sonraki yıl olabilir; Ocak duyurusundaki "15 Ağustos" olamaz. Bu, inceleme 14'teki kuralı daraltıyor.

## Ek (inceleme 24)

- **Bağlantı biçimleri:** Markdown referans tanımları ("[1]: javascript:...") ve otomatik bağlantılar ("<javascript:...>") de bilinen bağlantı olmalı. Bağlantı hedefleri, kısa referans etiketleri ve tanım satırları olgu metninden çıkarılıyor. Tanımsız "[x][999 TL]" metin olarak göründüğü için denetleniyor.
- **"tel:" hedefi** bir kaynaktaki ya da iletişim bilgisindeki telefonla aynı numaraysa geçiyor.
- **Bekletilen satırdan sonraki tampon** satır başı bilgisini bekletilen satırdan alıyor. Liste sayacı metindeki her satır başı maddesini sırayla okuyor. Mutasyonda iki değişiklik eşdeğer çıktı (cümleler her satır sonunda bölündüğü için); savunma olarak korunuyor.
- **Köşeli parantezde kimlik** yalnız parantez bir kimlikle (ya da "bkz./kaynak/see ...") başlıyorsa okunuyor. "[Form S1200]", "[Ek-S5 formu]" metin ve içindeki sayı olgu.
- **Cevapta birimsiz "5 120"** (düz boşluk) 5120 ya da 5 ile 120 olabilir. Birimle ("1 500 TL"), bölünmez ya da ince boşlukla yazılmışsa tek sayı (inceleme 17).
- Kullanılmayan `Facts.merge` kaldırıldı.

## Ek (inceleme 25)

- **İngilizce cevapta "2.00", "10.00 euros"** zaman bağlamı dışında kaynaktaki "2,00" ile eşleşiyor. "euro/euros/dolar/dollar" birim olarak tanınıyor.
- **Ardışık sayı sözcükleri:** küçük sayı büyükten sonra gelirse toplanıyor ("on beş" 15, "yüz iki" 102). Gelmezse yeni sayı başlıyor ("iki üç gün" 2 ve 3, aralık; 5 değil).
- **"bol", "tel", "sk"** yalnız büyük harfle ya da ardından rakamla kısaltma sayılıyor; "yer bol." cümleyi bitiriyor.
- **Reddedildi:** kesilen cevapta bekletilen parçadan sonraki tam cümleleri gösterme önerisi. Bekletilen parçadan sonraki metin onun devamı. Parça kaynağıyla birlikte denetleniyor; devamı tek başına gösterilirse anlam değişebilir. Kesilmiş bir cevabın reddedilmesi güvenli taraf (P2).

## Ek (inceleme 26)

- **Başka şemalı bağlantılar** ("javascript://...", "javascript:...", "ftp://...") bilinen sunucu ve yolu taşısa da geçmiyor. Bağlantı hedefinde yalnız http, https, mailto ve tel kabul ediliyor.
- **Bağlantı yolu büyük/küçük harfe duyarlı:** yalnız sunucu adı küçük harfe çevriliyor. Cevaptaki "http://" bağlantısı, kaynak o bağlantıyı "https:" olmadan veriyorsa geçiyor.
- **Kaynak metnindeki bağlantılar olgu değil:** "/duyuru/1500" ücreti dayanaklandırmıyor.
- **Atıftaki ikinci kimlik en çok iki basamaklı:** "[S1, S205 salonu]" içindeki S205 not olarak okunuyor.
- **Kaçışlı işaret** ("&lt;&lt;NO_ANSWER&gt;&gt;") inceleme 13'teki gibi kaynak alıntısı sayılıyor ve ret doğurmuyor; ama işaret gösterilen metinden çıkarılıyor.
- **Tek sayı sözcükleri** artık olgu sayılıyor ("otuz iş günü"). Ortak sözcük de olanlar ("bir", "on", "yedi", "yüz", "bin", "one") yalnız birimden önce ya da "yüzde"den sonra sayı.

## Ek (inceleme 27)

- **"altı"** ("formun altı") ve **"uc"** ortak sözcük olarak işaretlendi: yalnız birimden önce ya da "yüzde"den sonra sayı.
- **Türkçe harfsiz sayı ve birim sözcükleri** ("uc hafta", "dort yil", "gun", "kisi") de okunuyor; kazınmış kaynaklar ve harfsiz cevaplar denetimden kaçmıyor.

## Ek (inceleme 28)

- **Tam saat "17.00"** artık kaynaktaki çıplak "17" ("Madde 17") ile eşleşmiyor. Tam ondalık okuması yalnız kaynak sayıyı sıfır ondalıkla yazdıysa ("2,00", "10.00 TL") geçerli; bu, inceleme 25'teki gevşetmeyi daraltıyor.
- **Uydurma alan adları:** yol taşıyan her ana makine ("bit.ly/x", "kayit-uni.events/form") bağlantı sayılıyor. Yolsuz alan adları için TLD listesi genişletildi ("online", "xyz", "app" ...).
- **İngilizce büyük harfli sayı sözcükleri** ("FIVE") İngilizce kurallarla küçültülüyor; Türkçe küçültmede "fıve" oluyor ve kaçıyordu.

## Ek (inceleme 29)

- **İngilizce cevapta "İ"** ("İstanbul") metnin uzunluğunu bozmuyor; sayı sözcükleri yine okunuyor.
- **Her küçük harfli alan adı** ("basvuru.university.academy", "x.academy") bağlantı sayılıyor. En üst etiket en az iki harf ("e.g", "i.e" dışarıda). Büyük harf "Prof.Dr" gibi kısaltmaları dışarıda tutuyor.
- **Bağlantıdaki dengeli parantez** ("/form(evil)/x") bağlantının parçası; bilinen önek yetmiyor.
- **Bağlantı etiketi** ("[S205](...)") olgu denetiminde kalıyor; atıf sayılmıyor.

## Ek (inceleme 30)

- **Cümleler arasına bölünmüş bağlantı** ("[x](\njavascript:...)", "[a. b]: ...") gösterilen metnin bütünü üzerinde de denetleniyor.
- **Referans etiketleri** ("[S1][85]") ve **bağlantı başlıkları** ("[x](url \"9999 TL\")") olgu metninde kalıyor; tanımsız etiket metin olarak görünür, başlık ipucu olarak görünür. Sayısal etiketli referans bağlantıları ("[buraya][1]") artık reddedilebilir; model bunları kullanmıyor, kelime etiketleri sorunsuz.
- **Üniversite adları** ("Dokuz Eylül", "Ondokuz Mayıs", "19 Mayıs Üniversitesi") cevapta da kaynakta da olgu değil; kaynağın adı bir tarihi dayanaklandırmıyor.
- **Sondaki kırık işaret** ("<<NO_ANS") bekletilmiş ya da tamponda olsun, hiç gösterilmiyor.
- **Belirsiz eğik çizgili tarih** ("04/03/2026") yılını yine de belirtiyor.

## Ek (inceleme 31)

- **Üniversite adları** yalnız açık bir listeden çıkarılıyor ("Dokuz Eylül", "Ondokuz Mayıs", "19/29 Mayıs", "Onsekiz Mart" + "Üniversite"). "20 Hacettepe Üniversitesi öğrencisine" içindeki 20 olgu olarak kalıyor (inceleme 30'daki genel kural fazla yutuyordu).
- **Ana makinenin ilk etiketinde harf olmalı:** "5.kat'ında", "10.madde" bağlantı değil.
- **`_link_problem`** sebebi metin olarak döndürüyor ("ungrounded_link").
- **Telefon numarası** en çok iki ayırıcıyla bağlanan 7–14 rakam. " - " ile yan yana yazılmış iki numara ayrı okunuyor.

## Ek (inceleme 32)

- **"her iki"** sayı değil.
- **Referans tanımı** yalnız hedef bağlantıya benziyorsa (şema, "/", "<", noktalı ana makine). "[S1]: Önlisans Yönetmeliği" kaynak satırı; sözcükleri metin ve olgu olarak kalıyor.
- **ISO tarih** ("2011-12-05") kısa yıl aralığı sayılmıyor.
- **Kesme işaretinden sonra yapışık nokta** ("TL'dir.odeme") bağlantı değil. ASCII yazılmış iki Türkçe sözcük arasındaki boşluksuz nokta ("belirlenmistir.odeme") hâlâ bağlantı sayılıp reddedilebilir. Güvenlik tarafında kalındı: uydurma alan adını yakalamak daha önemli.
- **Ay adı kişi adı olarak** ("Kasım Bey", "Kasım hoca", "Nisan Yılmaz") ay sayılmıyor.
- **"vb.", "vs.", "etc."** büyük harfle başlayan sözcükten önce cümleyi bitiriyor.
- **Sondaki kırık işaret** görünür metin üzerinden kesiliyor ("<\u200b<NO").
- **Cevapta para birimi olmayan "4 100 kişilik"** 4100 ya da 4 ile 100 olabilir. Para biriminde ("1 500 TL") tek sayı (inceleme 24).

## Ek (inceleme 33)

- **Satırlara bölünmüş işaret** ("<\n<NO_ANSWER>>", "<<N\nO_ANSWER>>") gösterilmiyor. Tek başına "<" ve "<<N" satırları işaret başlangıcı olarak bekletiliyor. Her parça, önceden bırakılan metnin sonuyla birlikte de işarete karşı denetleniyor.

## Ek (inceleme 34)

- **Küçük harfle başlayan liste maddeleri** ("1. kimlik fotokopisi") akışta bir liste içinde madde sayılıyor: ya bir önceki maddenin devamı (2, 3, ...) ya da liste açan bir satırdan (":" ile biten) sonraki ilk madde. Tek başına satır başındaki "1. sınıf öğrencileri" sıra sayısı ve olgu olarak kalıyor.

## Ek (inceleme 35)

- **Cevaptaki tutar gün-ay okunmuyor:** "12.10 TL" kaynaktaki "12 Ekim"le eşleşmiyor. Mutasyonda "gün-ay okuması hiç yok" değişikliği eşdeğer çıktı: birimsiz noktalı belirteç cevapta zaten saat olarak okunuyor. Savunma olarak korunuyor.
- **Kaynaktaki saat ondalık tutar sayılmıyor:** yalnız zaman bağlamı dışındaki noktalı yazım ("not ortalaması 2.50") sayılıyor; "saat 14:30" "14,30 TL"yi dayanaklandırmıyor.
- **Uzun sayılar tam karşılaştırılıyor:** 28 basamaklı varsayılan duyarlık iki farklı referans numarasını aynı değere yuvarlıyordu; artık 400 basamak.

## Ek (inceleme 36)

- **Rakamlar arasındaki biçim işaretleri** ("**1**500", "1\.500", "1`500`") olgu okunmadan önce siliniyor; okurun gördüğü tek sayı tek sayı olarak denetleniyor.
- **Küçük harfli sonraki madde** yalnız bir önceki madde satırının hemen altındaysa madde sayılıyor. Boş satır ya da paragraf listeyi bitiriyor; "\n\n3. dönem öğrencileri" 3'ü belirtiyor. Boş satırlı ("gevşek") küçük harfli listeler bu yüzden reddedilebilir; güvenli taraf.

## Ek (inceleme 37)

- **Büyük harfli ve Türkçe harfli alan adları** ("KAYIT-UNI.ACADEMY", "kayıt-üniversite.com") bağlantı sayılıyor. Üst etiket tek hâlde (tümü küçük ya da tümü büyük) ASCII harf olmalı. "Prof.Dr", "prof.dr" (unvan), "yapılır.Ayrıca" (karışık hâl, Türkçe harf) metin olarak kalıyor.
- **Uzunluk için kesilen parça** artık `_split`'in kendisi tarafından işaretleniyor (`_Cut`); son karaktere bakarak tahmin edilmiyor. "... Dr. " noktasında kesilen parça da atfıyla birlikte denetleniyor.
- **Doğrusal iş:** her parça cevabın tamamıyla değil, son 2000 karakterlik pencereyle denetleniyor (işaret, bağlantı, liste girişi). 3000 kısa satırlık cevap testte doğrusal sürede bitiyor.

## Ek (inceleme 38)

- **Pencere kenarı:** dolu 2000 karakterlik pencere ilk boşluktan başlıyor; bağlantının ortasından ("ttps://...") başlayıp geçerli bağlantıyı reddetmiyor.
- **Kaynaktaki tam saat** ("Sınav 14.00 başlar") çıplak 14'ü dayanaklandırmıyor; yalnız "14.00" ya da "14,00" yazımını. Birimli tutar ("$10.00", "10.00 TL") düz sayı olarak okunmaya devam ediyor. Birimsiz "GPA 3.00" artık yalnız "3.00"ı dayanaklandırıyor; "3" reddedilebilir (güvenli taraf).
- **"No.lu", "Nr."** bağlantı değil.
- **Bilinen bağlantının kısaltılmış yolu** ("uni.edu.tr/duyuru", kaynak ".../duyuru/2026/takvim") bilinmiyor sayılıyor. Yalnız aynı bağlantı ya da çıplak ana makine ("uni.edu.tr") geçiyor.
- **Kaynakta büyük harfli İngilizce sayı sözcükleri** ("THIRTY DAYS") İngilizce kurallarla küçültülerek ayrı bir geçişte okunuyor.

## Ek (inceleme 39)

- **Para birimli kaynak tutarı** ("$12.10", "₺24.10") gün-ay sayılmıyor; "12 Ekim"i dayanaklandırmıyor.
- **Bitiş işaretinden sonra bekleme sınırlı:** 100 karakterden uzun boşluk dizisi ya da 400 karakterden uzun atıf zinciri gelince cümle bitiyor. Akış durmuyor, tampon büyümüyor, iş doğrusal kalıyor.

## Ek (inceleme 40)

- **Bilinen bağlantı ve telefonlar** artık modelin gördüğü kaynak metninin tamamından (metin, belge başlığı, bölüm başlığı, madde no) okunuyor; olgu havuzuyla aynı.
- **Nokta sonrası sık sözcük ve dosya uzantısı** ("card.the", "Node.js", "form.pdf", "UZM.DR") alan adı sayılmıyor; yollu biçim ("x.js/...") hâlâ bağlantı.
- **Diğer dilin sayı sözcükleri** de denetleniyor (İngilizce cevapta "otuz iş günü"). Tek sözcük yalnız kendi dilinin birimiyle sayı sayılıyor ("ten rengi" sayı değil). "iş günü" Türkçe birimlere eklendi.

## Ek (inceleme 41)

- **Açılı ayraçlı bağlantı hedefinde boşluk** ("[x](<https://uni.edu.tr/x evil/path>)", ayrıca başvuru tanımında) bilinmeyen bağlantı sayılıyor. Hedefin tamamı bağlantıdır; yalnız ilk sözcüğünü denetlemek uydurma sayfaya izin verirdi.

## Ek (inceleme 42)

- **Büyüklük sözcükleri** (milyon, milyar, trilyon; million, billion, trillion) sayı sözcüğü sayılıyor ve önündeki sayıyı çarpıyor: "2 milyar" kaynağın "2 milyon"unu tutmuyor.
- **Rakam + "bin"/büyüklük** tek sayı: "2 bin TL" = 2000 ("2.000 TL" ile eşleşir), "1,5 milyon" = 1.500.000.
- **Üç haneli kaynak kimliği** atıf listesinde ("[S1, S100]", "[S1] [bkz. S100]") var olmalı; sözcüklü not ("[S1, salon S205]") derslik olarak kalıyor.

## Ek (inceleme 43)

- **Karışık harfli üst etiket** ("Kayit.Academy", "Kayit.Help/form") bağlantı sayılıyor ve kaynakta yoksa reddediliyor. Eşleme büyük/küçük harfe duyarlı ASCII aralığıyla yapılıyor ki "ı" [a-z]'ye katlanmasın ("yapılır.Ayrıca" metin kalır).

## Ek (inceleme 44)

- **Tutulan satırda başlayan işaret** ("Bilgi <<NO\n" tutulmuş, ardından "_ANS") bitişte kesiliyor; kalan parça gösterilmiyor.
- **İngilizce cevapta belirsiz eğik çizgili tarih** ("04/03/2026") yalnız her iki okuma da kaynakta varsa ya da kaynak aynı biçimi yazıyorsa geçiyor. Bir okuyucu 4 Mart, diğeri 3 Nisan anlar. Belirsiz olmayan biçimler ("04/13/2026", "April 3, 2026") geçmeye devam ediyor.
- **Telefon numarası satır sonunda bitiyor;** aynı satırda numaradan sonra gelen sayı ("0312 210 50 00 15 Ağustos") için grup sınırındaki en az on haneli önekler de numara sayılıyor.

## Ek (inceleme 45)

- **Tutulan satırdaki işaret kesimi** yalnız tutulan satır ile kalan metin birlikte işaret oluşturuyorsa yapılıyor. "a << No" gibi işarete benzeyen bir satırdan sonraki tam ve atıflı cümle artık düşmüyor.

## Ek (inceleme 46)

- **Ölçekli sayı yazanın kuralıyla okunuyor:** Türkçe cevapta "2,5 milyon" 2,5 milyondur, 25 milyon değil; "1.500 bin" 1,5 milyondur.
- **Açıkça İngilizce kaynak** (en az 3 İngilizce işlev sözcüğü ve Türkçenin iki katından fazla) "en" kuralıyla okunuyor: "1,500" 1500'dür, 1,5 değil. Az sözcüklü metin "any" kalıyor.
- **Art arda ölçek sözcükleri** ayrı sayı: "iki bin üç bin" 2000 ve 3000; "iki milyon beş yüz bin" tek sayı.
- **Bitiş işareti olmayan çok uzun parça** (4800 karakterden uzun) reddedilmiyor, olduğu gibi denetleniyor. Dayanaksız ya da atıfsız sayı yine düşüyor.
- **Cevaptaki düz ondalık** ("12.10", "25.10") yalnız tarih bağlamında ("12.10'da", "25.10 tarihinde") gün-ay okunuyor; kaynağın "12 Ekim"i düz ondalığı dayanaklandırmıyor.
