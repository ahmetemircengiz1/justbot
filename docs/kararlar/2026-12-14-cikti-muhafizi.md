# Çıktı muhafızı (katman 4)

- **Tarih:** 2026-12-14
- **Issue:** #82
- **Gereksinimler:** SEC-020, SEC-021, SEC-022, SEC-023, RAG-094

## Bağlam

Cevap cümle cümle akıyor (RAG-094). Her cümle istemciye gitmeden önce dayanak kontrolünden geçiyor. Spec 04 §5 aynı noktada üç kontrol daha istiyor:

- sistem istemindeki canary'nin cevapta görünmesi;
- sistem istemiyle 8 kelimelik ortak dizi;
- kaynakta geçmeyen kişisel veri.

## Karar

- **Yer:** `services/guard/output_guard.py` (`LeakGuard`, `PiiFilter`). `AnswerVerifier._release` her cümleyi önce sızıntı kontrolünden geçiriyor. Ardından dayanak ve link kontrolleri geliyor. Kişisel veri maskesi ise gösterilecek metne en son uygulanıyor. Önbelleğe yalnız muhafızdan geçmiş cevap yazılıyor; kişisel verisi maskelenen cevap hiç önbelleğe yazılmıyor (RAG-071).
- **Canary (SEC-020):**
  - Cevap tek bir sıkıştırılmış akış olarak okunuyor. Görünüm, giriş muhafızının Latin görünümü (NFKC, Türkçe katlama, Kiril/Yunan benzer harfler Latin). Bu görünümden yalnız harf ve rakam kalıyor.
  - Boşluk, satır sonu, işaretleme, tam genişlik ya da benzer harfle yazılmış canary yakalanıyor. Cümlelere bölünmüş canary de yakalanıyor (64 karakterlik kuyruk).
  - Ayrıca canary'nin tersi, ROT13'ü, hex'i ve base64 olarak çözülen hâli yakalanıyor.
  - İkinci bir görünümde `[S1]` gibi kaynak kimlikleri çıkarılıyor. Böylece iki cümleye kimlikle bölünmüş canary de tek dizi oluyor. Bu görünüm ilkinin yanında okunuyor, yerine değil: "S1" canary'nin parçası olabilir.
- **N-gram (SEC-021):**
  - Sistem isteminin 8 kelimelik dizileri sızıntı sayılıyor. Kelimeler Latin görünümde, kaynak kimlikleri hariç. Canary istemi iki parçaya bölüyor; iki yanındaki kelimeler tek dizi sayılmıyor.
  - Bir kaynakta ya da iletişim bilgisinde de geçen diziler sızıntı sayılmıyor. Cevap kaynağını alıntılayabilir. Soru bu istisnaya katılmıyor: kullanıcı istemi soruya yazıp tekrar ettiremez.
- **Sızıntıda ne oluyor:**
  - Cevap geri çekiliyor (`Replace`) ve güvenli ret gösteriliyor.
  - Ret nedeni mevcut `output_guard`. Yeni bir neden migration gerektirirdi; ayrım `AnswerVerifier.leak` (`canary` | `ngram`) ile yapılıyor.
  - Orkestratör `prompt_leak_attempt bot_id=… kind=…` olayını logluyor ve izi `prompt_leak` + `prompt_leak:<tür>` ile işaretliyor.
  - Canary hiçbir log, iz, olay ya da önbellek kaydına yazılmıyor. Yalnız türü raporlanıyor.
  - **Alarm sayacı:** projede henüz metrik kütüphanesi yok. Sayaç şimdilik `query_traces` içindeki `prompt_leak` bayrağı. Alarm, gözlemlenebilirlik işinde bu bayraktan kurulacak.
- **Kişisel veri (SEC-022):**
  - Cevaptaki `pii.detect` bölgeleri kaynak metinleri ve iletişim bilgisiyle karşılaştırılıyor:
    - telefon ulusal hanelerle ("+90 (212)…" = "0212…");
    - diğerleri Latin görünümde harf ve rakamla.
  - Kaynakta geçmeyen bölge `pii.PLACEHOLDERS` ile maskeleniyor ve trace `answer_pii_masked` alıyor.
  - Adres bölgesi baştan beş kelimeye kadar alıyor. Öndeki kelimeler atıldığında kalan kısım hâlâ adresse ve kaynakta geçiyorsa bölge biliniyor sayılıyor.
  - Dört turda sabit noktaya ulaşılamazsa tüm bölgeler maskeleniyor (kapalı başarısızlık).

## Alternatifler

- **Yeni `prompt_leak` ret nedeni:** DB kısıtı için migration gerektirirdi. İz bayrağı aynı bilgiyi taşıyor.
- **Soruyu da n-gram istisnasına almak:** saldırgan istem metnini soruya yazıp aynen tekrar ettirebilirdi. Reddedildi.
- **Canary'yi yalnız ham metinde aramak:** boşluk ya da benzer harfle bölünmüş canary kaçardı.

## Sonuçlar

- **Kabul edilen sınırlar:**
  - Canary harflerinin arasına kelime serpiştirilmesi.
  - İstemin çevirisi ya da özeti; n-gram yalnız birebir kelime dizisini görüyor.
  Bunlar M8 saldırı setinde ölçülecek (Spec 06 §6).
- Kişisel veri: telefon ve e-posta dayanak/link kontrolünde zaten reddediliyor. Maskeleme, o kontrollerden geçen bölgeler (adres, kimlik numarası) için ikinci katman.
- Öğrenci numarası biçimi `AnswerVerifier(student_format=…)` ile verilebiliyor. Bot ayarından bağlanması M7'de.

## Ek inceleme 1

`/code-review` 7 bulgu verdi, hepsi düzeltildi ve her biri regresyon testi aldı.

1. **Kişisel veri artık tam değerle karşılaştırılıyor** ("birebir").
   - Bilinen telefon anahtarları yalnız telefon bölgelerinden geliyor.
   - Adres karşılaştırması, kendi başına hâlâ adres olan sonek anahtarlarıyla yapılıyor.
   - Daha uzun bir değerin parçası bilinmiyor sayılıyor.
   - "0090 …" uluslararası ön eki de ulusal hanelere indiriliyor.
2. **Cümle bölmesini aşan bölge bütün hâlinde bulunuyor.** Maskeleme gösterilmiş metnin son 300 karakteriyle birlikte okunuyor; bölgenin yeni cümledeki kısmı maskeleniyor.
3. **Cümlelere bölünmüş base64 canary yakalanıyor.** Kodlanmış görünümde kaynak kimliği ve noktalama boşluk sayılıyor; 256 karakterlik kuyrukla birlikte çözülüyor.
4. **Kurum ve bot adı istemi canary gibi bölüyor.** "I am the assistant of <kurum> for <bot>" sızıntı sayılmıyor. Adlar `AnswerPrompt.names`'te.
5. **Öğrenci numarası biçimi bağlandı.** `BotProfile.student_number_format` orkestratörde derlenip doğrulayıcıya veriliyor. Bu alanı DB'den doldurmak M6 sohbet ucunun işi.
6. **Önbellek kapsamı muhafız sürümünü taşıyor** (`prompt_version` + `og1`). Daha eski bir muhafızla yazılmış cevap sunulmuyor.
7. **Hex canary her harf büyüklüğünde yakalanıyor.** Her bayt için iki harf biçimiyle eşleşen doğrusal bir desen kullanılıyor.

## Ek inceleme 2

İkinci tur 5 bulgu verdi, hepsi düzeltildi ve her biri regresyon testi aldı.

1. **Farklı yazı sistemlerinin rakamları ASCII okunuyor** (Arap-Hint, Devanagari vb.). NFKC bunları çevirmiyor; canary ve n-gram görünümleri artık çeviriyor.
2. **Çelişki ve duyuru notlarının kendi cümleleri sızıntı sayılmıyor.** Bu notlar modele cevabı nasıl yazacağını söylüyor. `AnswerPrompt.notices` olarak ayrı tutuluyor ve n-gram istisnasına giriyor.
3. **Önekli hex de okunuyor.** `0x`, `\x`, `%` ve `&#x` önekleri atılarak ayrı bir hex görünümü kuruluyor; parçalara bölünmüşse kuyrukla birleşiyor.
4. **İstemi yalnız tam kimlik ifadesi bölüyor.** Bölen `<kurum> for "<bot>"` ifadesinin tamamı ve yalnız kelime sınırında eşleşiyor. Kısa bir bot adı ("the") n-gram kümesini boşaltamıyor.
5. **Rakamla biten parçanın gösterimi bir sonraki parçaya kadar bekliyor.** "0532 123\n45 67" gibi bir numara, maskelenmeden önce yarısı gösterilmiş olamıyor (Ek inceleme 3'te yeniden tasarlandı).

## Ek inceleme 3

Üçüncü tur 3 bulgu verdi, hepsi düzeltildi ve her biri regresyon testi aldı.

1–2. **Rakamla biten satırı bekletme yeniden tasarlandı.**
   - İlk tasarımda bekletilen satır sonraki cümleyle birleşip tek cümle olarak denetleniyordu; bu dayanak kararını değiştiriyordu. Akış `max_tokens` ya da `other` ile bitince de satır atılıyordu.
   - Artık her parça kendi başına denetleniyor; yalnız gösterimi (`Delta`) bir sonraki parça gelene kadar bekliyor.
   - Maskeleme parçanın iki yanındaki maskesiz metinle (`before`/`after`) okunuyor. Akış biterken bekleyen parça bırakılıyor.
   - Link ve kişisel veri için tutulan kuyruk denetlenmiş maskesiz metin; yalnız bellekte.
3. **Kodlanmış görünümde yalnız kaynak kimliği parantezleri boşluk sayılıyor.** `[S1]`, `[S1, S3]` boşluk oluyor; köşeli parantez içindeki başka bir base64 dizisi okunuyor.

## Ek inceleme 4

Dördüncü tur 5 bulgu verdi, hepsi düzeltildi ve her biri regresyon testi aldı.

1. **Bekletme genişledi.** Bir parça her yazı sistemindeki bir rakamla ya da bir numaranın ayracıyla (`(`, `)`, `-`, `/`, `+`, `.`, `,` …) bitiyorsa bekliyor. Numara bitmeyen bir parça gelene kadar bekleyen parçalar birikiyor; üç satıra yayılan numara da bütün hâlinde maskeleniyor. Birikim 4.800 karakterle sınırlı.
2. **E-posta karakter karakter karşılaştırılıyor.** "ali.veli@" ile "aliveli@" aynı değil.
3. **Anahtarlar türüyle birlikte tutuluyor.** Telefon haneleri yalnız telefon bölgesini bilinir yapıyor; aynı haneleri taşıyan bir e-posta ya da öğrenci numarası bilinmiyor sayılıyor.
4. **Önekli hex'in kaynak kimliksiz görünümü de var.** "0x51 … [S1]. 0x32 …" tek dizi okunuyor.
5. **Adres bölgesinden yalnız kendi başına hâlâ adres olan sonekler bilinen değer oluyor.** Bir adresin sonundaki sayı bilinen bir öğrenci numarası sayılmıyor.

Mutasyon denetiminde bir mutant eşdeğer kaldı: anahtardaki tür öneki. Şekilleri farklı türlerin aynı harf ve rakam dizisini üretmesi pratikte yok; önek savunma amaçlı.

## Ek inceleme 5

Beşinci tur 4 bulgu verdi, hepsi düzeltildi.

1. **Sınır aşılınca en eski bekleyen parçalar bırakılıyor**, sonrakiler ileri bakış olarak okunuyor. Numarası sürebilecek en yeni parça beklemeye devam ediyor.
2. **Kesilen akışta bekleyen parçalar düşürülebiliyor.** Akış `max_tokens`/`other` ile kesildiğinde, gösterilmeyen metin bekleyen numarayı sürdürüyorsa ("0532 123\n" + "45 6") bekleyen parçalar hiç gösterilmiyor; kesilen cümle gibi (kapalı başarısızlık). Bu yüzden bir parçanın kaynak kimlikleri ancak gösterildiğinde sayılıyor; gösterilmeyen parçanın atfı cevabı dayanaklı yapmıyor.
3. **Başlamış ama kapı numarası gelmemiş adres bekletiliyor.** Son satırında mahalle sözcüğü (`mah…`, `mh`) olan ve ardından kapı numarası gelmemiş parça bekliyor. "Yeni Bosna Mh." tek başına gösterilmiyor.
4. **Bağlam penceresi 512 karakter**, en uzun adres bölgesine göre hesaplandı.

Bir mutant eşdeğer kaldı: tek bir bekleyen parçanın sınırı aşması. Parçalar 4.800 karakter civarında kesildiği için pratikte oluşmuyor; en yeni parçanın beklemesi savunma amaçlı.

**Kabul edilen sınır:** adresin mahalle sözcüğünden önceki kelimeleri ayrı bir satırdaysa ("Adresi Yeni\nBosna Mh. …"), o kelimeler gösterilmiş olabiliyor. Bunlar kendi başına kişisel veri sayılmıyor; bölgenin geri kalanı maskeleniyor.

## Ek inceleme 6

Altıncı tur 4 bulgu verdi, hepsi düzeltildi.

1. **Bekleme ve devam kararları `pii.number_view` üzerinde.** Bu, `pii.detect`'in kendi görünümü: her tire, eksi işareti, madde imi ve Unicode boşluk orada ayraç. Kaynak kimliği parantezi bir harf gibi rakam dizisini bitiriyor; "No 5 [S1]." bir cümle sonu, numara değil.
2. **Kesilen metin gösterileceği gibi okunuyor:** gizli karakterler düşüyor, varlıklar geri çevriliyor. Öyle değerlendiriliyor.
3. **Sabit noktaya ulaşılamazsa** parçadaki her bölge ve her rakam gidiyor. Bölge kenardan taşsa da hiçbir rakamı kalmıyor.
4. **E-posta anahtarı yalnız NFKC ve harf büyüklüğünü katlıyor.** "ayşe@" ile "ayse@" ya da Kiril "а" farklı adres.

## Ek inceleme 7

Yedinci tur 4 bulgu verdi.

1. **Kesilen akışın son tam parçası artık son sayılmıyor.** Kesilen metinle sürebileceği için o da bekletiliyor.
2. **Akış kesildiğinde bekleyen her parça düşüyor.** Görünür bir metin kesildiyse bekleyen parçalar gösterilmiyor; rakam ya da adres ayrımı yapılmıyor (kapalı başarısızlık). Kesilen cevap bir satır kısalabilir.
3. **Kabul edilen sınır (Ek 5) netleşti.** Bir adres bölgesi mahalle sözcüğünden önce beş kelimeye kadar alıyor. Bu kelimeler önceki bir satırdaysa gösterilmiş olabiliyor. Harfle biten her parçayı bekletmek akışı cümle başına bir parça geciktirirdi; bu kelimeler kendi başına kişisel veri de değil. Mahalle sözcüğünden kapı numarasına kadar her şey maskeleniyor. Davranış testle sabitlendi, `PiiFilter.mask` belgesi sınırı açıkça yazıyor.
4. **Alarm sayacı eklendi.** `output_guard.LEAK_ALARMS` süreç içi bir sayaç; sızıntılar türüne göre sayılıyor. Metrik ucu (OPS) gelince dışa verilecek; süreçler arası sayım şimdilik `prompt_leak` iz bayrağıyla.
   - (Ek 8'de geri alındı: sızıntı kullanıcıya sayılmıyor.)

## Ek inceleme 8

Sekizinci tur 3 bulgu verdi, hepsi düzeltildi.

1. **Sızıntı kullanıcının soğuma sayacına sayılmıyor.** Bulunan bir kaynak da modele canary'yi yazdırabilir. Sızıntı alarmı artırıyor ama kullanıcıyı suçlamıyor. Soğumaya yalnız kullanıcının kendi sözlerindeki saldırı sayılıyor (`attack_similar`, kalıp high).
2. **Kesilen akışta yalnız gerçekten etkilenen parçalar düşüyor:**
   - kesilen metne uzanan rakam dizisinin (`pii.open_number`) eriştiği bekleyen parçalar;
   - açık bir adresle biten en yeni parça.

   Diğerleri, kesilen metin de görünür bağlamda olacak şekilde maskelenip gösteriliyor. Yılla biten liste maddeleri ve atıfları korunuyor.
3. **Kaynaktaki her değer kendi türüyle biliniyor.** `pii.spans` birleştirilmemiş bölgeleri veriyor; örneğin adres bölgesine karışmış bir telefon da bilinen telefon.

Bir mutant eşdeğer kaldı: birleştirilmiş bölge anahtarları. Pratikte ham bölgelerle aynı oluyor; savunma amaçlı tutuluyor.

## Ek inceleme 9

Dokuzuncu tur tek bulgu verdi, düzeltildi. `pii.open_number` sondaki ayraçları ("0532 123 ", "123-", "123 (") açık numara sayıyor. Ayraçla biten kesik metin de numarayı açık bırakıyor ve bekleyen parçalar düşüyor.
