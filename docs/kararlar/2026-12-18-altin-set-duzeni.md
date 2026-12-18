# Altın set: şema, varyantlar, ayrım ve kilitli set koruması (#126)

Tarih: 2026-12-18 · Durum: kabul · Spec: 06 §2.1 (EVL-001, EVL-002, EVL-003 d, EVL-005)

## Bağlam

Koşucu (#129), CI gerileme kapısı (#130) ve yayın kapısı (#131) tek bir madde biçimi okuyacak. Kilitli test seti yalnız final raporunda ve büyük karşılaştırma deneyinde okunmalı (EVL-005); bu, "dikkat edelim" düzeyinde değil, kodla zorlanmalı. Varyantlar ve ayrım, her koşuda aynı sonucu vermeli; aksi hâlde deneyler karşılaştırılamaz.

## Karar

1. **Şema** EVL-002 ile birebir (`eval/golden.py`, pydantic):
   - bilinmeyen alan reddedilir;
   - cevaplanabilir madde anahtar bilgi ve kaynak taşır, cevaplanamaz madde taşımaz (yasak ifade taşıyabilir);
   - kimlikler dosyalar arasında da tekildir;
   - her hata dosya ve satır numarasını söyler.
   - **Etiketler sorunun dilinde yazılır** (`lang`); metrikler (#128) etiketi bu dilde okur.
2. **Kilitli set koruması:** `load`, çözümlenmiş yolunda `locked` bölümü olan her dosyayı açmadan reddeder (`LockedSetError`). Bağlantı ya da ".." ile korumanın etrafından dolaşılamaz; büyük-küçük harf fark etmez. Yalnız açık `allow_locked=True` izin verir; bunu yalnız final raporu kullanır. CI ve DOE asla vermez.
3. **Varyantlar** maddenin saf fonksiyonlarıdır:
   - **Yazım hatası:** id'nin özetiyle seçilen, yalnız harften oluşan bir kelimede iki iç harfin yeri değişir. Rakam, tarih ve kod hiç değişmez.
   - **Türkçe karakter katlama:** yalnız soruda; etiketler harflerini korur, çünkü cevap kontrolü katlar.
   - **Takip sorusu:** iki turludur. Asıl soru önce sorulur, ardından yalnız onunla anlamlı olan "kısaca tekrar söyler misin?" gelir; böylece cevap bağımsızlaştırmaya (RAG-020) dayanır.
   - **İngilizce çeviri:** canlı model gerektirdiği için yalnız bir kancadır (`Translator`).
   - Varyant kimliği `taban~tür` biçimindedir; genişletme ikinci kez bir şey eklemez.
   - Varyant `reviewed_by` taşımaz, çünkü ekibin incelediği taban maddedir.
4. **Ayrım:** soru türü × dil × cevaplanabilirlik tabakalarında yapılır ve önceki ayrımı hatırlar.
   - Daha önce ayrılmış bir el yapımı madde tarafını korur. `split` komutu mevcut dev ve kilitli dosyaları okur; kilitli dosyayı açabilen tek yer burasıdır. Yeni maddeleri bunlara ekler.
   - Her tabakanın yeni maddeleri, id'lerinin SHA-256 özeti sırasıyla, dev'i bütün tabakanın %60'ına (yuvarlanmış) kadar doldurur; kalanı kilitli sete gider.
   - Taze bir ayrım her tabakada tam paydır. Büyüyen bir ayrım, önceki tarafların izin verdiği kadar bu paya yaklaşır.
   - Bir varyant tabanıyla aynı tarafa gider; aynı soru iki tarafa sızmaz. Aynı maddeyi ikinci kez ayırmak reddedilir.
5. **Dağılım raporu:** `python -m eval.golden report …` EVL-001 hedeflerine göre eksikleri listeler (≥ 400 madde, %20 cevaplanamaz, %15 İngilizce, %15 yazım hatalı ya da katlanmış, %10 takip, birden çok bot varsa bot başına ≥ 30).

## Alternatifler

- **Kilitli seti ayrı bir depoda ya da şifreli tutmak:** reddedildi. İki kişilik ekipte işletme yükü fazla; yol düzeyindeki koruma ve testi yeterli.
- **Rastgele tohumla ayrım:** reddedildi. Tohum değişirse set değişir.
- **Her maddenin tarafını yalnız kendi özetiyle sabitlemek (`özet / 2⁶⁴ < 0,6`):** inceleme 1'den sonra denendi, reddedildi. Kararlıdır, ama tabakalı değildir: küçük bir tabaka tümüyle dev'e ya da kilitli sete düşebilir (inceleme 3). Hafızalı ayrım hem kararlıdır hem tabakalıdır.
- **Hafızasız, tabaka içinde özet sırasıyla ilk %60:** ilk sürüm buydu, reddedildi. Yeni bir madde sıranın başına girince mevcut bir dev maddesini kilitli sete itebiliyordu (inceleme 1).

## Sonuçlar

- JSON Lines yalnız `\n` ile bölünür. `str.splitlines`, bir JSON dizesinin ham taşıyabileceği U+0085 ve U+2028 karakterlerinde de bölerdi; property test bunu buldu.
- Canlı madde üretimi (#132) ve ekip kontrolü (EVL-004) bu şemayı kullanır.

## Ek inceleme 1 (code review, medium)

Beş önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü; kalan ikisi eşdeğerdir.

1. **Ayrım kararsızdı:** yeni bir madde, mevcut bir dev maddesini kilitli sete itebiliyordu.
   - **Düzeltme:** önce taraf maddenin kendi özetiyle sabitlendi; inceleme 3'te bunun yerine hafızalı ayrım geldi (karar 4).
2. **Yazım hatası varyantı "MATH101" gibi kodların harflerine dokunabiliyordu.**
   - **Düzeltme:** yalnız bütünüyle harften oluşan kelimeye dokunulur.
3. **Çeviri varyantı İngilizce maddeye Türkçe etiket bırakabiliyordu.**
   - **Düzeltme:** soru, önceki turlar, anahtar bilgiler ya da yasak ifadeler çevrilmeden kaldıysa hata verilir.
4. **`split` komutu kilitli parçayı korumanın dışına yazabiliyordu.**
   - **Düzeltme:** `--locked` bir `locked` klasöründe, `--dev` ise dışında olmalıdır.
5. **BOM'lu UTF-8 dosya ilk satırda reddediliyordu.**
   - **Düzeltme:** dosyalar `utf-8-sig` ile okunur.

## Ek inceleme 2 (code review, medium)

Dört önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü.

1. **Çeviri kontrolü fazla katıydı:** iki dilde aynı yazılan etiketleri ("1.500 TL", "05.01.2027", "MATH101") çevrilmemiş sayıyordu.
   - **Düzeltme:** soru değişmiş olmalı. Çevrilmemiş sayılan yalnız Türkçe harf taşıyan metindir; harfsiz ya da harf içermeyen etiket olduğu gibi kalabilir.
2. **Çeviri varyantının kimliğini çevirmen belirliyordu:** id, bot, sınıf, cevaplanabilirlik ve kaynaklar çevirmenden geliyordu.
   - **Düzeltme:** varyant taban maddeden kurulur; çevirmenden yalnız metinler alınır. Böylece ayrımdaki tarafı değişmez.
3. **Varyant olmayan bir maddenin id'si "~" taşıyabiliyordu.**
   - **Düzeltme:** "~" yalnız varyant id'sinde bulunabilir.
4. **Yazım hatası tümü büyük harfli kısaltmalara ("AKTS") ve adres parçalarına ("ubs.ogrenci.edu.tr") dokunabiliyordu.**
   - **Düzeltme:** bu ikisine dokunulmaz.

## Ek inceleme 3 (code review, medium)

Altı önemli bulgu ve bir küçük bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü.

1. **Ayrım tabakalı değildi;** ayrıca yeni bir parti, kilitli seti yalnız kendi maddeleriyle eziyordu.
   - **Düzeltme:** hafızalı ayrım (karar 4).
2. **Yazım hatası ay ya da gün adını bozabiliyordu** ("15 Şubat"); bu, sorudaki tarihi değiştirir.
   - **Düzeltme:** ay, gün ve sayı adlarına (ekli hâlleri dahil) dokunulmaz.
3. **Elle yazılmış yazım hatalı ya da Türkçe karaktersiz sorular raporda sayılmıyordu.**
   - **Düzeltme:** `noisy` alanı eklendi.
4. **Bazı geçersiz girdiler ham hata yığınıyla çöküyordu:** çok uzun sayı, derin iç içelik, yanlış kodlama, olmayan dosya.
   - **Düzeltme:** hepsi dosya ve satır adıyla `GoldenError` olur.
5. **Çeviri önceki turları ya da etiketleri düşürebiliyordu.**
   - **Düzeltme:** tur ve etiket sayıları korunmalıdır.
6. **Küçük bulgu:** koruma yalnız tam `locked` adlı bölümü tanıyordu.
   - **Düzeltme:** `locked` ile başlayan her bölüm reddedilir (`locked-backup/`, `locked.jsonl`).

## Ek inceleme 4 (code review, medium)

Üç önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü.

1. **Yazım hatası "üçüncü", "onuncu" gibi sıra sayılarına dokunabiliyordu.**
   - **Düzeltme:** kısa adlar dahil her ay ve sayı adıyla başlayan kelimeye dokunulmaz. Bu yalnız seçeneği daraltır, hiçbir olguyu değiştirmez.
2. **`split --expand`, önceki parçalarda zaten bulunan bir varyantı yeniden üretebiliyordu.**
   - **Düzeltme:** genişletme önceki parçaların id'lerini de görür.
3. **İkinci dosyanın yazımı başarısız olursa parti yarım kalıyordu ve yeniden denemek "zaten ayrıldı" ile reddediliyordu.**
   - **Düzeltme:** iki parça önce yan dosyalara yazılır, ikisi de yazılınca yerlerine konur. Başarısız bir yazım önceki parçaları olduğu gibi bırakır.

## Ek inceleme 5 (code review, medium)

Altı önemli bulgu vardı. Beşi düzeltildi; biri zaten karşılanıyordu. Mutantların hepsi öldü.

1. **İkinci dosyanın yerine konması başarısız olursa ayrım yarım kalıyordu.**
   - **Düzeltme:** her eski parça `.old` olarak yanda tutulur. Bir yerine koyma başarısız olursa yapılanlar geri alınır, parçalar önceki ayrım olarak kalır.
2. **Eşlenmemiş vekil karakter (`\ud800`) taşıyan bir madde yazımda çökebiliyordu.**
   - pydantic'in kendi dizi denetimi bu metni zaten reddediyor (bulgudaki "`validate` geçerli sayar" iddiası doğru değil). Bunu koruyan bir test eklendi; yazım adımı kodlama hatasını da yakalar.
3. **Bir varyant, temiz sorusu olsa da tabanın `noisy` işaretini taşıyordu.**
   - **Düzeltme:** takip ve çeviri varyantları `noisy` değildir.
4. **Çeviri tarih ve sayıları değiştirebiliyordu** ("5 Ocak" → "January 6").
   - **Düzeltme:** soru, turlar ve her anahtar bilgi alternatifi, her metnin kendi dilinde okunan aynı tarih, saat ve sayıları taşımalıdır (iki yönlü). "1.500 TL" → "1,500 TL" doğru bir çeviridir.
5. **Ayrışık (NFD) yazılmış Türkçe harfler katlama, çeviri denetimi ve yazım hatasından kaçıyordu.**
   - **Düzeltme:** her metin NFC'ye çevrilir.
6. **`python -m eval.golden` depo kökünden `app` modülünü bulamıyordu.**
   - **Düzeltme:** `eval` paketi backend kökünü yola ekler; komutu depo kökünden çalıştıran bir test eklendi.

## Ek inceleme 6 (code review, medium)

İki önemli bulgu vardı; ikisi de düzeltildi. Mutantların hepsi öldü.

1. **Çeviri denetimi özel adları ("Davutpaşa", "Yıldız") çevrilmemiş Türkçe sayıyordu.**
   - **Düzeltme:** taban maddede aynen geçen, büyük harfle başlayan bir kelime ad sayılır ve harfleriyle kalabilir. Küçük harfli bir Türkçe kelime ("kampüsünde", "üzerinden") hâlâ çevrilmemiş sayılır.
2. **Yazım hatası İngilizce sıra sayılarına ("second"), birim kelimelerine ("months", "kredi") ve bir sayının hemen ardındaki kelimeye dokunabiliyordu.**
   - **Düzeltme:** bunların hiçbirine dokunulmaz. Bir kodun rakamları ("CENG-101") sayı sayılmaz.

## Ek inceleme 7 (code review, medium)

Beş önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü.

1. **Cümlenin büyük harfli ilk kelimesi ad sayılıyordu** ("Öğrenci certificate…" geçiyordu).
2. **Yalnız etiketlerde geçen bir ad ("Davutpaşa Kampüsü") sayılmıyordu.**
   - **Düzeltme (1 ve 2):** ad sayılan kelime taban maddede aynen geçer ve şunlardan biridir: soruda ya da turlarda cümle ortasında büyük harfle yazılmış; bir etikette büyük harfle yazılmış; ya da İngilizce metnin cümle ortasında büyük harfle yazdığı bir kelime (İngilizce orada yalnız adları büyük yazar).
3. **Sayı kelimesinden sonraki birime ("üç aydır") yazım hatası gelebiliyordu.**
   - **Düzeltme:** "ay", "kat", "TL" de korunur; bir sayı kelimesinin hemen ardındaki kelimeye de dokunulmaz.
4. **Yarıda kesilmiş bir çalıştırmanın bıraktığı `.old`/`.new` dosyası, önceki ayrımın tek kopyası olabilir; yeni bir ayrım bunu yok sayıyordu.**
   - **Düzeltme:** böyle bir dosya varsa ayrım reddedilir; önce bir kişi dosyaya bakar.
5. **Kilit koruması depo dışındaki üst klasörlere de bakıyordu** ("lockedown-projects/justbot" her dosyayı okunmaz yapıyordu).
   - **Düzeltme:** depo içindeki bir yolda yalnız depo kökünün altındaki bölümler denetlenir; depo dışındaki yol bütünüyle denetlenir.

## Ek inceleme 8 (code review, medium)

Beş önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü.

1. **Yazım sırasında başarısız olan bir `.new` dosyası kalıyor, sonraki her ayrımı durduruyordu.**
   - **Düzeltme:** dosya yazılmadan önce temizlik listesine girer.
2. **Bir sayıdan hemen önceki kelime ("Math 101", "Oda 204") yazım hatası alabiliyordu.**
   - **Düzeltme:** bu kelimelere dokunulmaz.
3. **Kesme işaretinden sonraki ek ("3'üncü", "Ekim'deki") ayrı kelime sayılıyordu.**
   - **Düzeltme:** bu eklere dokunulmaz.
4. **Çeviride yasak ifadelerin tarih ve sayıları karşılaştırılmıyordu.**
   - **Düzeltme:** onlar da iki yönlü karşılaştırılır.
5. **Bir etiketin büyük harfli ilk kelimesi ("Başvuru…") ad sayılıyordu.**
   - **Düzeltme:** etiketlere de sorudaki kural uygulanır. Cümleyi açan bir kelime, ancak ardından tarih kelimesi olmayan büyük harfli bir kelime geliyorsa ad sayılır ("Davutpaşa Kampüsü", "Öğrenci İşleri").
   - İnceleme 7'deki üçüncü işaret kaldırıldı: İngilizce metnin cümle ortasında büyük yazdığı kelime, bir adı unutulmuş bir Türkçe kelimeden ("When does Başvuru end?") ayıramıyordu.
   - **Bilinen sınır:** yalnız cümle başında geçen tek kelimelik bir ad ("Davutpaşa kampüsünde…") çevrilmemiş sayılır ve çeviri reddedilir. Yanlış bir ret, çeviri yeniden denenerek ya da elle düzeltilerek giderilir. İngilizce sete Türkçe metin sızması ise ölçümü bozar; güvenli taraf seçildi.

## Ek inceleme 9 (code review, medium)

İki önemli bulgu vardı; ikisi de düzeltildi. Mutantların hepsi öldü.

1. **Yumuşamış sıra sayısı ("dördüncü") ve "yarım" yazım hatası alabiliyordu.**
   - **Düzeltme:** "dörd", "yarım" ve "buçuk" da korunur.
2. **Türkçe harfsiz yazılmış Türkçe metin ("kayit ne zaman bitiyor") çeviri diye geçebiliyordu.**
   - **Düzeltme:** bir metnin düz kelimelerinin (küçük harfli, en az 3 harfli, sayı ya da birim olmayan) yarısından fazlası, katlanmış hâliyle taban maddenin kelimesiyse metin çevrilmemiş sayılır.
   - **Bilinen sınır:** iki dilde aynı yazılan kelimeler ("online form") yanlış bir ret doğurabilir; çeviri yeniden denenir ya da elle düzeltilir.

## Ek inceleme 10 (code review, medium)

Bir önemli bulgu vardı; düzeltildi.

1. **İki dilde aynı yazılan tek kelimelik etiketler ("online", "pdf") çevrilmemiş sayılıyordu** (inceleme 9'da yazılan sınır).
   - **Düzeltme:** çoğunluk testi en az iki düz kelimeli metne uygulanır; tek kelimelik metin yalnız Türkçe harflerle denetlenir.
   - **Bilinen sınır:** Türkçe harfsiz, tek kelimelik, çevrilmemiş bir etiket ("kaydi") geçer. Bu yalnız o etiketin denetimini zayıflatır: yasak ifade İngilizce cevapta zaten görünmez, eşik metriği yanlışlıkla geçmez.

## Ek inceleme 11 ve özet

On birinci turda önemli bulgu çıkmadı.

| Tur | Önemli | Düzeltildi | Zaten karşılanıyordu |
|---|---|---|---|
| 1–10 | 39 | 38 | 1 (inceleme 5, madde 2) |
| 11 | 0 | – | – |

Ayrıca bir küçük bulgu (inceleme 3) düzeltildi. Bilinen sınırlar inceleme 8, 9 ve 10'da yazılıdır.
