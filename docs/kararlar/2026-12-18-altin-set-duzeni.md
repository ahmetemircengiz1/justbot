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
4. **Ayrım:** soru türü × dil × cevaplanabilirlik tabakalarında taban maddelerin %60'ı dev setine gider (yuvarlanır). Sıra id'nin SHA-256 özetiyle belirlenir, rastgelelik yoktur. Bir varyant tabanıyla aynı tarafa gider; aynı soru iki tarafa sızmaz.
5. **Dağılım raporu:** `python -m eval.golden report …` EVL-001 hedeflerine göre eksikleri listeler (≥ 400 madde, %20 cevaplanamaz, %15 İngilizce, %15 yazım hatalı ya da katlanmış, %10 takip, birden çok bot varsa bot başına ≥ 30).

## Alternatifler

- **Kilitli seti ayrı bir depoda ya da şifreli tutmak:** reddedildi. İki kişilik ekipte işletme yükü fazla; yol düzeyindeki koruma ve testi yeterli.
- **Rastgele tohumla ayrım:** reddedildi. Tohum değişirse set değişir; özet sıralaması tohum gerektirmez ve madde eklendiğinde mevcut maddelerin tarafı değişmez.

## Sonuçlar

- JSON Lines yalnız `\n` ile bölünür. `str.splitlines`, bir JSON dizesinin ham taşıyabileceği U+0085 ve U+2028 karakterlerinde de bölerdi; property test bunu buldu.
- Canlı madde üretimi (#132) ve ekip kontrolü (EVL-004) bu şemayı kullanır.
