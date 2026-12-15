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

## Ek inceleme 1

Birinci tur 4 bulgu verdi: 3'ü düzeltildi, 1'i gerekçesiyle kabul edildi.

1. **Silme konuşma kilidini alıyor.** Cevap hâlâ akarken silme isteği 409 `conversation_busy` alıyor. Böylece akan cevabın satırı yabancı anahtarsız kalmıyor; cevap önce eksiksiz saklanıyor.
2. **Süresi dolmuş konuşma da silinebiliyor.** Satırlar temizlik işine kadar durduğu için son kullanıcının silme hakkı süre filtresine takılmıyor. Okuma uçları (geri bildirim, atıf) süresi dolmuşa yine 404 veriyor.
3. **Cevap önbelleği silinmiyor (kabul edildi).** Önbellek kaydı bilerek silinmiyor:
   - Önbelleğe yalnız PII bulunmayan ve geçmişe dayanmayan, bağımsız sorular giriyor (`cache.py`, `pii_found`/`depends_on_history`).
   - Kayıt özneye ya da konuşmaya bağlı değil; botun paylaşılan cevabı olarak 7 günde temizleniyor.
   - Son kullanıcıya önbellek silme yolu açmak, herkesin paylaşılan önbelleği tekrar tekrar boşaltıp LLM maliyetini şişirmesine izin verirdi (kötüye kullanım).
4. **`feedback` tablosunda PUBLIC'in yetkileri geri alınıyor.** Migration 019'a `REVOKE ALL ON feedback FROM PUBLIC` eklendi; diğer sohbet tablolarıyla aynı.

## Ek inceleme 2

İkinci tur 1 önemli bulgu ve 2 küçük bulgu verdi.

1. **Arada silinen konuşmaya giden soru 404 alıyor.** Soru kaydı, konuşma kilidi altında konuşmanın hâlâ var olduğunu yeniden denetliyor; silme de aynı kilidi alıyor. `prepare`'den sonra silinen bir konuşmaya giden soru artık 500 değil, `error not_found 404` olayı alıyor. Soru hakkı harcanmıyor.
2. **Cevap önbelleği:** Ek inceleme 1'in 3. maddesinde gerekçesiyle kabul edildi; değişiklik yok.
3. **Kiracı izolasyonu testinin yorumu düzeltildi.** Sohbet tabloları RLS katalog taramasında kalıyor (zorunlu RLS, yabancı satır yok). HTTP anlık görüntüsü bu tabloları okumuyor; uçların sahiplik testleri `test_chat_helpers.py`'de.

## Ek inceleme 3

Üçüncü tur 2 bulgu verdi, ikisi de düzeltildi.

1. **Silmeyle yarışan geri bildirim 404 alıyor.** Mesaj bulunduktan sonra silme commit edilirse geri bildirim eklemesi yabancı anahtar hatası (23503) veriyor; bu artık 500 değil 404. Diğer bütünlük hataları olduğu gibi yükseliyor.
2. **Yardımcı çağrıların kendi kovası var.** Yardımcı çağrılar oturum ve widget katmanında sorulardan ayrı sayılıyor. Oturum başına dakikada soru sınırının 3 katı kadar çağrıya izin veriliyor. Birkaç atıf açmak ya da puan vermek sonraki soruyu 429'a düşürmüyor. IP, kurum ve global katmanları ortak, çünkü bunlar kaba kötüye kullanım tavanları.

## Ek inceleme 4

Dördüncü tur 1 bulgu verdi, düzeltildi.

**Yardımcı çağrıların widget ve IP katmanı da ayrı ve ölçekli.**
- Oturum, widget ve IP kovaları sorularınkinden ayrı; her birinde soru sınırının 3 katı yer var. IP için `RequestScope.ip_bucket` kullanılıyor.
- Ek inceleme 3'teki "IP ortak" ifadesinin yerini bu karar alıyor. Kurum (dakikada 30.000) ve global (dakikada 300.000) tavanları ortak kalıyor: bunlar tek bir widget'ın yükünün çok üstündeki kaba kötüye kullanım tavanları.
- Kalan sınır: bir kurumun tüm yükü kurum tavanına dayanırsa yardımcı çağrılar da sorularla birlikte 429 alır. Bu, tavanın amacı olan aşırı yük durumudur.
