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
4. **Ayrım:** her el yapımı maddenin tarafı yalnız kendi id'sinin SHA-256 özetiyle sabitlenir (`özet / 2⁶⁴ < 0,6` ise dev). Rastgelelik yoktur. Madde eklemek ya da çıkarmak başka bir maddenin tarafını değiştirmez. Bir varyant tabanıyla aynı tarafa gider; aynı soru iki tarafa sızmaz.
   - Her tabakada (soru türü × dil × cevaplanabilirlik) her madde dev'e aynı olasılıkla gider; tabaka payı tam %60 değil, ona yakındır.
   - `split` komutu her tabakanın payını yazdırır (`dev_shares`).
   - Kararlılık, payın tam tutmasından önce gelir: dev deneylerinde kullanılmış bir soru sonradan kilitli sete geçerse test sızmış olur.
5. **Dağılım raporu:** `python -m eval.golden report …` EVL-001 hedeflerine göre eksikleri listeler (≥ 400 madde, %20 cevaplanamaz, %15 İngilizce, %15 yazım hatalı ya da katlanmış, %10 takip, birden çok bot varsa bot başına ≥ 30).

## Alternatifler

- **Kilitli seti ayrı bir depoda ya da şifreli tutmak:** reddedildi. İki kişilik ekipte işletme yükü fazla; yol düzeyindeki koruma ve testi yeterli.
- **Rastgele tohumla ayrım:** reddedildi. Tohum değişirse set değişir.
- **Tabaka içinde özete göre sıralayıp ilk %60'ı almak:** ilk sürüm buydu, reddedildi. Payı tam tutturur, ama yeni bir madde sıranın başına girince mevcut bir dev maddesini kilitli sete itebilir (inceleme 1).

## Sonuçlar

- JSON Lines yalnız `\n` ile bölünür. `str.splitlines`, bir JSON dizesinin ham taşıyabileceği U+0085 ve U+2028 karakterlerinde de bölerdi; property test bunu buldu.
- Canlı madde üretimi (#132) ve ekip kontrolü (EVL-004) bu şemayı kullanır.

## Ek inceleme 1 (code review, medium)

Beş önemli bulgu vardı; hepsi düzeltildi. Mutantların hepsi öldü; kalan ikisi eşdeğerdir.

1. **Ayrım kararsızdı:** yeni bir madde, mevcut bir dev maddesini kilitli sete itebiliyordu.
   - **Düzeltme:** taraf, maddenin kendi özetiyle sabitlenir (karar 4).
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
