# Çelişki tespiti: kural tabanlı, aramayı engellemeyen

Tarih: 2026-12-20 · İlgili: #154 · ING-060, ING-061, RAG-062

## Bağlam

Aynı botta bir yönetmelik "ders kaydı 15 Eylül" derken bir duyuru "22 Eylül" diyebilir. Yönetici bunu görmeli, model de cevapta iki tarihi birden vermeli (RAG-062). Spec LLM kullanmamayı şart koşuyor.

## Karar

1. **Ne zaman:** belgenin yeni sürümü güncel olunca, indeksleme işleminden sonra ayrı bir işlemde. Her yeni parça, botun **başka belgelerinden** aramada olan en yakın 5 parçayla (kosinüs ≥ 0,85, aynı embedding modeli) karşılaştırılır. Bu adım hata verirse iş başarısız olmaz; yalnız log.
2. **Ne karşılaştırılır:** tarih, para tutarı, yüzde, süre ve birimli sayı (AKTS, kredi, puan, kişi…). Her değer, aynı cümlede ona en yakın (≤ 120 karakter) **konu kelimesine** bağlanır: başvuru, son gün, kayıt, harç, ücret, burs, sınav, devam, staj, kontenjan, mezuniyet, itiraz, ortalama, AKTS, ders, dönem. Konusuz değer alınmaz.
3. **Ne çelişki sayılır:** iki parça aynı konu ve türde **birer** değer veriyor ve değerler farklı. Bir konu için birden çok değer veren parça (tarih tablosu) o konuda karşılaştırılmaz. Aynı değerin başka yazımı (15.09.2026 = 15 Eylül 2026, 2 hafta = 14 gün) çelişki değil; yılı yazılmamış tarih her yılla uyumlu; iş günü takvim günüyle karşılaştırılmaz.
4. **Kayıt:** `conflicts` (iki parça, tür, konu, iki değer, durum). Parçalardan biri silinince kayıt da gider; parça aramadan çıkınca panelde görünmez.
5. **Panel:** her üye okur, Owner/Editor `çözüldü`/`yok say` der (geri açabilir); her karar denetim kaydında.
6. **Cevap:** seçilen kaynaklar arasında açık çelişki varsa prompt iki bilginin de tarihleriyle verilmesini ister (RAG-062). Okunamazsa cevap yine üretilir, genel duyuru kuralı geçerli kalır.

## Alternatifler

- **LLM ile karşılaştırma:** spec yasaklıyor; ayrıca maliyetli ve deterministik değil.
- **Bütün sayıları karşılaştırmak:** madde numaraları, yıllar ve telefonlar yüzünden çok yanlış alarm. Reddedildi.

## Sonuçlar

- Konu listesi dışındaki çelişkiler kaçar (ör. bina adı). Liste panelden gelen geri bildirimle büyütülebilir.
- "Politika" türü (izin var/yok) kural tabanlı güvenilir yakalanamadığı için yok; spec 01'deki tür listesi buna göre güncellendi.

## Ek inceleme 1 (#154, `/code-review medium`): 8 bulgu, hepsi düzeltildi

- "2026 yılı" süre sanılıyordu: süre sayısı en çok üç hane.
- Süre biriminden sonra her harf kabul ediliyordu ("3 ayrı"): yalnız Türkçe ek listesi.
- "try 3 times" tutar sanılıyordu: `try` para birimi değil; `tl` kelime başında olmalı.
- İç içe konu kelimeleri ("son başvuru" / "başvuru") aynı ifadeye farklı konu veriyordu: üst üste binen eşleşmede uzun olan kazanır.
- Komşu araması yalnız aramadaki parçalara bakıyordu; onay ya da inceleme bekleyen içerik sonradan açılınca çelişki hiç aranmıyordu: komşu, diğer belgelerin güncel sürümlerinden seçiliyor, panel yine yalnız ikisi de aramadaysa listeliyor.
- Binlerce satırlık tek INSERT sürücü sınırına (32.767 parametre) takılıyordu: 500'lük gruplar.
- Kayıt listede değilken verilen karar yazılıp 404 dönüyordu: listede olup olmadığı yazmadan önce, aynı işlemde denetleniyor.
- Önbellekteki cevaplar çelişki durumunu bilmiyordu: yeni çelişki bulununca ve her kararda botun içerik sürümü artıyor.

## Ek inceleme 2: 4 bulgu, hepsi düzeltildi

- Reddedilmiş ya da süresi geçmiş parçalar beş komşu yerini dolduruyordu: komşu adayı reddedilmemiş ve süresi geçmemiş olmalı.
- Filtreli HNSW araması botun satırlarını bulamadan bitebiliyordu: aramadaki gibi `hnsw.iterative_scan = relaxed_order` ve `ef_search` 80.
- Kapalı ek listesi yaygın halleri kaçırıyordu ("20 günden", "10 iş gününde"): ayrılma, çoğul, ilgi ve yönelme ekleri eklendi. 999'dan büyük süreler bilerek okunmuyor (yıllarla karışıyor).
- Denetimden sonra aramadan çıkan kayıt 500 veriyordu: yeniden okumada yine 404.

## Ek inceleme 3: 5 bulgu, hepsi düzeltildi

- Aramadan çıkan kayıtta 404 oturum kapandıktan sonra veriliyordu; karar yine yazılıyordu: 404 oturumun içinde, karar geri alınıyor.
- `ni`/`na` ekleri "aynı" kelimesini ay sanıyordu: çıkarıldı, test eklendi.
- Süresi geçmiş ama henüz süpürülmemiş etkin parça komşu yeri alıyordu: süre denetimi etkinlikten bağımsız.
- `relaxed_order` en yakın beşi kaçırabiliyordu: `strict_order`.
- Reddedilen parça sonradan onaylanabildiği hâlde komşu adayı değildi: yeniden aday. Tespit yalnız indekslemede çalıştığı için bu bir ödünleşim; reddedilen parçalar yer kaplayabilir.

## Ek inceleme 4: 3 bulgu, hepsi düzeltildi

Önceki iki tur aynı ödünleşimin iki yüzünü buldu: aramada olmayan parçalar ya hiç karşılaştırılmıyor (sonradan geri gelince çelişki kaçıyor) ya da beş komşu yerini dolduruyordu.

- **Karar:** komşular iki ayrı kotadan seçiliyor: aramadaki parçalardan en yakın beş, aramada olmayanlardan (bekleyen, reddedilen, süresi geçen) en yakın beş. Geri gelebilecek parçalar da karşılaştırılıyor, ama aramadaki bir komşuyu dışarı itemiyor.
- "iş gününe" yönelme hâli yeniden okunuyor: `ne`/`na` yalnız `u` ile biten birimden sonra ("aynı" yine ay değil).

## Ek inceleme 5: 2 bulgu, hepsi düzeltildi

- İyelik + yönelme ve bulunma ekleri ("10 gününe", "2 haftasına") eklendi, testleri var.
- Aramada olmayan parçalar için ikinci tarama, botta böyle bir parça yoksa hiç çalışmıyor (önce tek bir `EXISTS` sorgusu). Ölçüm yapılmadı: OPEN; canlı veride `perf-measurement` ile ölçülecek.

## Ek inceleme 6: bulgu yok

## Ek not: çevrimdışı değerlendirme

Çelişki sorgusu veritabanı olmadan (`db=None`, sahte arayıcıyla çevrimdışı değerlendirme) `AttributeError` verip `conflicts_unavailable` bayrağı koyuyordu; değerlendirme bunu kesinti sayıp koşuyu reddediyordu (eval suite'inde 32 test kırmızıydı, verify_local eval'e dokunulmadığı için koşmamıştı). Veritabanı yoksa okunacak çelişki tablosu da yoktur: sorgu atlanır, bayrak konmaz. Serviste veritabanı her zaman vardır; oradaki davranış değişmedi.
