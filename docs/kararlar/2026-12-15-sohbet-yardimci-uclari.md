# Sohbet yardımcı uçları: geri bildirim, silme, atıf ayrıntısı

- **Tarih:** 2026-12-15
- **Durum:** kabul edildi
- **İlgili:** Spec 05 §3, Spec 01 §5.4, RAG-140, SEC-002, SEC-030, SEC-031, SEC-062, ARC-031; issue #96

## Bağlam

Widget, sohbet ucunun (#95) yanında üç yardımcı çağrıya ihtiyaç duyuyor:
- cevaba 👍/👎 vermek;
- son kullanıcının kendi konuşmasını silmesi;
- bir atfın ayrıntısını açmak.

Bu çağrıların her biri yalnız oturumun kendi satırlarına ulaşmalı.

## Karar

- **Kimlik doğrulama:** her çağrı soru gibi doğrulanıyor: oturum token'ı DB'den yeniden denetleniyor ve yalnız sohbet origin'inden kabul ediliyor. İstek katmanları her sorgudan önce sayılıyor (SEC-062).
- **Erişim:** başka öznenin, widget'ın ya da kurumun satırı, süresi dolmuş konuşma ve bilinmeyen kimlik aynı 404'ü alıyor.
- **Geri bildirim (`POST /v1/chat/feedback`, 204):**
  - Yalnız asistan mesajına verilebiliyor; cevap başına tek satır var, yeniden gönderilen geri bildirim öncekini güncelliyor (upsert).
  - Neden kodu (`wrong`, `incomplete`, `irrelevant`, `outdated`, `other`) ve yorum yalnız 👎 ile kabul ediliyor.
  - Yorum en çok 500 karakter. Kurumun öğrenci numarası biçimiyle maskelenip maskeden sonra kesiliyor (ARC-031).
  - Yeni `feedback` tablosu (migration 019) RLS altında. Uygulama rolü yalnız puan, neden, yorum ve zaman kolonlarını güncelleyebiliyor.
- **Silme (`DELETE /v1/chat/conversations/{id}`, 204):**
  - Uygulama rolü `conversations` üzerinde DELETE yetkisi aldı. Mesajlar, izler ve geri bildirimler cascade ile gidiyor; RLS altında doğrulandı.
  - İkinci silme 404 dönüyor.
- **Atıf ayrıntısı (`GET /v1/chat/sources/{citation_id}`):**
  - Atfın kalıcı kimliği `<mesaj kimliği>.<n>` biçiminde. Akıştaki `citations` olayı her atfa bu kimliği `citation_id` olarak ekliyor.
  - Ayrıntı, cevapla birlikte saklanan (maskeli, #95) atıftan dönüyor; alıntı en çok 1.000 karakter, `Cache-Control: no-store`.

## Alternatifler

- **Atıflara ayrı tablo ve kimlik:** gerek yok. Mesaj kimliği ve sıra numarası zaten eşsiz, sahiplik denetimi de mesajın konuşmasından geliyor.
- **Atıf ayrıntısını güncel chunk'tan okumak:** belge değişince cevabın dayandığı metin kaybolurdu. Saklanan alıntı, kullanıcının gördüğü cevapla tutarlı.
- **Geri bildirimi değiştirilemez yapmak:** kullanıcı fikrini değiştirebilmeli. Upsert yalnız ilgili kolonlara dokunuyor.
- **Silmeyi yumuşak silme yapmak:** son kullanıcının "sil" isteği gerçek silme bekliyor; 90 günlük süre dolunca da satırlar zaten gidiyor.

## Sonuçlar

- Panelde geri bildirim ekranı (M7) ve ret + 👎'den bilgi boşluğu kümeleri (RAG-141) bu tabloyu okuyacak.
- Uygulama rolünün konuşma silme yetkisi yalnız RLS ve uçtaki sahiplik filtresiyle sınırlı. `test_rag_data` artık bu yetkiyi kilitlemiyor; sahiplik testleri `test_chat_helpers.py`'de.
