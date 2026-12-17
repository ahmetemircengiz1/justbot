# Panelde konuşmalar ve geri bildirim (#111)

- **Tarih:** 2026-12-17
- **Durum:** Kabul
- **İlgili:** Spec 05 §6.1 (Konuşmalar), API-006, API-060; SEC-002, SEC-030, SEC-031, SEC-049, SEC-132

## Bağlam
Kurum üyeleri, ziyaretçilerin botlarla konuşmalarını görmek istiyor: neyin yanlış cevaplandığını (👎) ve neyin hiç cevaplanmadığını (ret). Konuşma, mesaj ve geri bildirim tabloları M6'dan beri var, ama panelin okuyacağı bir uç yoktu. Kayıtlar yalnız maskeli metin tutuyor (SEC-031).

## Karar
1. **İki uç, her üye (Viewer dahil):**
   - `GET …/{id}/conversations`: liste. Filtreler `bot_id`, `feedback=down` (en az bir 👎 alan cevabı olan konuşmalar) ve `refused=true` (en az bir reddi olan konuşmalar).
   - `GET …/{id}/conversations/{cnv}`: ayrıntı. Mesajlar en eskiden başlıyor, imleçli (sayfa başına en çok 100).
   - Başka kurumun konuşması, bilinmeyen ya da biçimsiz kimlik aynı 404'ü alıyor.
2. **Çıkışta yeniden maskeleme:**
   - **Ne maskeleniyor:** her metin kurumun **o anki** öğrenci no deseniyle yeniden maskeleniyor: önizleme, mesaj, atıf başlığı ve madde no, geri bildirim yorumu.
   - **Neden:** desen sonradan tanımlandıysa ya da eski bir maskeleyici bir şeyi kaçırdıysa, maskesiz metin panele yine çıkmamalı.
   - **Maliyet:** maskeleme idempotent, maskeli metin aynen dönüyor. Bedeli istek başına en çok 100 metnin taranması.
   - **Önizleme:** önce bütün metin maskeleniyor, sonra 160 karakterde kesiliyor. Önce kesmek, sınıra denk gelen bir e-postanın yarısını maskeleyiciden kaçırırdı.
3. **Gösterilmeyenler:**
   - ziyaretçinin özne özeti (`anon_subject_hash`) ve iç kimlikler;
   - süresi dolmuş konuşmalar (`expires_at` geçmiş, saklama temizliğini bekleyenler);
   - atıfların alıntı metni (`snippet`).
   - Atıf bağlantısı yalnız http(s) ise dönüyor; panel de yalnız http(s) adresini bağlantı yapıyor.
4. **Ret sayımı:** "yarıda kalan" cevap (`interrupted`: ziyaretçi ayrıldı, süre doldu ya da kesinti oldu) botun reddi sayılmıyor. Filtrede ve sayaçta yok; ayrıntıda ayrı bir notla gösteriliyor.
5. **Sıra ve imleç:**
   - **Sıra:** liste başlangıç zamanına göre sıralanıyor (`order=newest`, panel en yeniden başlıyor). Son etkinlik zamanı değişebildiği için sayfalama ona dayanmıyor.
   - **İmleç:** liste imleci kurum, bot, filtreler ve sıraya bağlı; mesaj imleci konuşmaya bağlı. Başka bir bağlamda kullanılan imleç 400 alıyor.
6. **Panel:**
   - **Liste:** ilk soru (bağlantı), bot, başlangıç, mesaj, 👎 ve ret sayıları; filtreler ve "daha fazla göster".
   - **Ayrıntı:**
     - mesajlar düz metin olarak gösteriliyor (React kaçışlıyor; HTML yorumlanmıyor);
     - atıflar, ret nedeni ve geri bildirim (puan, neden, yorum) de gösteriliyor.
   - **Filtrelerin ömrü:**
     - ayrıntıdan dönünce filtreler korunuyor;
     - çıkış yapınca unutuluyor.

## Alternatifler
- **Okurken maskelememek (yalnız saklarken maskelemeye güvenmek):** öğrenci no deseni sonradan girilirse önceki kayıtlar maskesiz kalır. "Hiçbir yanıtta maskesiz metin yok" kabul ölçütü bunu kaldırmaz.
- **Son etkinliğe göre sıralamak:** sayfalar arasında konuşma kayar ya da tekrar eder.
- **Konuşma görüntülemeyi denetim kaydına yazmak:** Spec bunu istemiyor ve metin zaten maskeli. Personel erişimi ayrı ve SEC-050'yle kapalı. Gerekirse ayrı iş.

## Sonuçlar
- Kiracı izolasyon taraması (`test_tenant_isolation.py`) `conversation_id` kanaryasını ve iki sayfalı konuşma listesini kapsıyor.
- Bilgi boşluğu kümeleri (#114) ve gösterge paneli (#112) aynı tablolardan okuyacak.
