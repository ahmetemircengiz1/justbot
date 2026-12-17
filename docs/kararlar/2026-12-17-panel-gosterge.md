# Panelde gösterge paneli (#112)

- **Tarih:** 2026-12-17
- **Durum:** Kabul
- **İlgili:** Spec 05 §6.1 (Gösterge paneli), API-006, API-060; SEC-002, SEC-031, SEC-049, SEC-063

## Bağlam
Spec 05 §6.1 kurumun ana ekranında son 7/30 günün özetini istiyor: soru sayısı, cevaplanan/ret oranı, 👍 oranı, önbellek isabeti, token ve maliyet, bütçe doluluğu, en çok sorulan konular. Veriler zaten var: `messages`, `feedback`, `query_traces` (M6) ve Redis'teki kota defteri (#94). "Konular" için soruları kümelemek M10'un işi; henüz yok.

## Karar
1. **Tek uç, her üye:** `GET …/{id}/dashboard?days=7|30`. Yalnız iki pencere var; başka değer 422.
2. **Pencere yerel günlerle:** bugün dahil son `days` gün, içerik saat diliminde (`CONTENT_TIMEZONE`, kota bütçeleriyle aynı). Günlük dağılım boş günleri sıfırla doldurur, böylece grafik ve tablo her zaman `days` satırdır.
3. **Ne sayılıyor:**
   - **Soru:** ziyaretçinin mesajları.
   - **Cevaplanan / ret:** asistan mesajları; ret `refusal_reason` dolu olanlar. Yarıda kalan cevap (`interrupted`, #111 ile aynı) ve yalnız arama sonucuyla verilen cevap (`search_only`: model kullanılamadı, zaman aşımı ya da bütçe doldu) botun reddi değil; ayrı sayılır, oranlara girmez. Oranın paydası cevaplanan + ret.
   - **👍 oranı:** penceredeki cevapların puanları; paydası 👍 + 👎.
   - **Önbellek, token:** penceredeki cevapların `query_traces` satırları.
   - **Maliyet:** o token'lar × ayarlı liste fiyatı (`LLM_PRICE_INPUT/OUTPUT_MICRO_USD_PER_MTOK`, milyon token başına mikro-dolar). Fiyat tanımlı değilse `null` ve ekranda "–"; asla yanlış bir "$0,00" değil. Ekranda tahmini olduğu yazar.
   - Payda sıfırsa oran "–" gösterilir, %0 değil.
4. **Süresi dolmuş konuşma sayılmaz:** konuşma ekranının gördüğünün aynısı; saklama temizliğini bekleyen veri hiçbir yerde kullanılmaz.
5. **"En çok sorulan konular" yerine en çok atıf alan belgeler:** M10'daki konu kümeleri gelene kadar, penceredeki cevapların en çok kaynak gösterdiği 5 belge (her cevap bir belgeyi bir kez sayar). Başlık çıkışta kurumun güncel öğrenci no deseniyle maskelenir ve 200 karakterde kesilir (önce maskeleme, sonra kesme). Maskeleme iki başlığı eşitlerse sayıları birleşir. Nesne olmayan ya da başlığı metin olmayan atıf atlanır. Ekranda bunun geçici bir yaklaşım olduğu yazar.
6. **Bütçe doluluğu:** kurumun bu ayki **faturalanan** token'ı (`quota:billed:institution:{id}:{YYYY-MM}`) / kurum bütçesi (`monthly_token_budget`, 0 ise platform varsayılanı). Rezerve edilip henüz kapanmamış tahminler sayılmaz. Defter kurumun bütün ücretli çağrılarını tutar (sohbet, test konsolu, belge işleme); ekranda bu yazar.
7. **Redis yoksa:** bütçe `null` döner, ekran "şu an alınamıyor" der, diğer sayılar gelir. Bu bir okuma; kota kapısı yine kapalı başarısız (SEC-065).
8. **Panel:** kurumun ana ekranı (Genel bakış).
   - Özet kartları, bütçe için `<meter>` (tek nötr renk; "doldu" metinle söylenir), günlük soru sayısı için tek serili çubuk grafik.
   - Grafik `role="img"` + özet cümlesi; tablo karşılığı "Tablo olarak göster" altında (gün, soru, cevaplanan, ret). Üzerine gelince günün sayıları görünür.
   - Seçilen pencere kurum başına hatırlanır, çıkışta unutulur.

## Alternatifler
- **Konuları şimdi basit bir yöntemle çıkarmak (anahtar kelime sayımı):** soru metnini işlemek gerekir; maskeli de olsa ziyaretçi metninden "konu" üretmek M10'un tasarımına (kümeleme, isimlendirme) bağlı. Yarım bir yöntem sonra geri alınması zor bir beklenti yaratır.
- **Bütçede rezerve edileni göstermek:** kapı onu kullanır, ama süren çağrıların tahminleri (çıkış tavanı) sayıyı geçici olarak şişirir; kurum için anlamlı olan faturalanan.
- **Pencereyi UTC günleriyle almak:** Türkiye'de gece 00:00–03:00 arası sorular bir önceki güne yazılırdı.
- **Grafik kütüphanesi:** tek serili çubuk için gereksiz; elle SVG paketi büyütmüyor (150,4 KB gzip, bütçe 200).

## Sonuçlar
- Sorgular kurumun penceresindeki mesajları tarar; `messages` için kurum + zaman indeksi yok. Demo ölçeğinde sorun değil; gerçek trafikte ölçülüp gerekirse indeks ya da günlük özet tablosu eklenir (OPEN).
- M10 gelince "en çok atıf alan belgeler" konu kümeleriyle değiştirilir ya da yanına eklenir.
- Kurum saklama süresini 30 günden kısa tutarsa 30 günlük pencere eksik görünür; bu, saklama kuralının doğal sonucu.

## Ek inceleme 1 (code review, medium)
- **Kurum değişince pencere taşınıyordu (düzeltildi):** Genel bakış ekranı kurum değişince yeniden kurulmuyordu; A'da seçilen 30 gün B'ye geçiyordu. Diğer ekranlar gibi kurum kimliğiyle anahtarlandı; regresyon testi var (düzeltme olmadan kırmızı).
- **Emoji'li başlık zod sınırını aşar mı (oluşmuyor):** sunucu başlığı 200 kod noktasında kesiyor; zod 4.6.7 da kod noktası sayıyor (200 emoji = 400 UTF-16 birimi `.max(200)`'den geçiyor, elle denendi). Sınır aynı kaldı; test bu davranışı kilitliyor.
- **Saat dilimi (sertleştirildi):** yazım hatalı `CONTENT_TIMEZONE` zaten açılışta reddediliyor (`config.py`), bu yüzden 500 senaryosu oluşmuyor. Yine de SQL'deki gün gruplaması artık Python'un çözdüğü bölge adını kullanıyor; pencere ve gruplama hep aynı bölgede.

## Ek inceleme 2 (code review, medium)
- **Maliyet hep $0 görünürdü (düzeltildi):** `query_traces.cost_micro_usd` sütununu yazan kod yok; toplamı hep 0'dı. Gösterge artık bu sütunu okumuyor: maliyet, penceredeki token'ların ayarlı liste fiyatıyla çarpımı. Fiyat ayarı yoksa (varsayılan 0) maliyet `null` döner ve ekranda "–" ile "fiyat tanımlı değil" yazar. Regresyon testleri: fiyatsız `null`, fiyatla tam hesap (izin kendi sütunu okunmuyor), Hypothesis ile yuvarlama.
- **Sınır:** fiyat bugünkü fiyat; değişirse geçmiş pencere de yeni fiyatla hesaplanır. İz satırına çağrı anındaki maliyeti yazmak orkestratöre dokunur; ayrı bir iş (kullanıcıyla birlikte incelenecek: gerçek fiyat değerleri ve izde maliyet).

## Ek inceleme 3 (code review, medium)
- **"Yalnız arama" cevabı ret sayılıyordu (düzeltildi):** bütçe dolunca verilen arama sonucu cevabı (`search_only`) botun reddi değil. Yarıda kalan gibi ayrı sayılıyor, oranlara girmiyor; ekranda "Cevaplanmayan" kartının notunda yazıyor. Böylece bütçe dolan bir ayda ret oranı yapay olarak %100'e çıkmıyor.
- **"Doldu" uyarısı kapıdan geç geliyordu (düzeltildi):** kota kapısı ayrılmış sayaca (faturalanan + süren çağrıların tahmini) bakıyor; panel yalnız faturalananı okuyordu. Artık ikisi de dönüyor (`used`, `reserved`); ölçek faturalananı gösteriyor, "doldu" ikisinden büyüğüne göre çıkıyor ve ayrılmış fazlaysa ayrıca yazıyor.
- **Aynı başlık iki botta birleşiyordu (düzeltildi):** atıf belgeyi yalnız başlığıyla anıyor (kaynak kimliği `S1` gibi bir sıra no; belge kimliği yok), bu yüzden belge kimliğiyle gruplanamıyor. Gruplama artık bot + başlık; tabloda bot sütunu var.
- **Kalan sınırlar (belgelendi):** aynı bottaki aynı başlıklı iki belge tek satır; bir belgenin başlığı sürümler arasında değiştiyse iki satır. Maskelemenin eşitlediği iki başlık sayılarını topluyor; ikisine birden atıf yapan bir cevap iki kez sayılır. Bu yalnız kişisel veri taşıyan başlıklarda olur. Kesin çözüm atıfa belge kimliği yazmak (orkestratör değişikliği, M10'daki konu çalışmasıyla birlikte ele alınacak).

## Ek inceleme 4 (code review, medium)
- **"Yalnız arama" nedeni yanlış yazılıyordu (düzeltildi):** `search_only` yalnız bütçe dolunca değil, model devre kesicisi açıkken, model zaman aşımında ya da hata verdiğinde ve cevaplanabilirlik ölçülemediğinde de veriliyor. Gösterge ve konuşma ayrıntısı artık nedeni kesinleştirmiyor: "model kullanılamadı ya da bütçe doldu". Ayrımı yapmak için iz satırına neden yazmak gerekir; sonraya bırakıldı.
