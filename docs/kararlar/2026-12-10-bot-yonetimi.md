# Bot yönetimi uçları

- **Tarih:** 2026-12-10
- **Durum:** Kabul
- **İlgili:** Spec 04 §7.4 rol matrisi, SEC-002, SEC-045, API-006, API-061, ING-071; issue #33

## Bağlam
Kaynaklar bota bağlı; M3'te yükleme ve not uçlarından önce panelde bot oluşturmak, düzenlemek ve silmek gerekiyor. Yayınlama M8 yayın kapısına kalıyor.

## Karar
- **Uçlar:** `/admin/api/institutions/{id}/bots[/{bot}]`. Okuma her üyeye açık. Oluşturma ve düzenleme Owner ve Editor'a açık. Silme yalnız Owner'a açık; ayrıca son 10 dk TOTP (SEC-045) ve gövdede `confirm_name` (API-061) gerekiyor. Silme `POST …/delete` ile yapılıyor, çünkü onay gövdesi taşıyor (üye çıkarma ile aynı biçim).
- **Yetki işlem içinde de:** rota bağımlılığı rolü DB'den okuyor. Her yazma, kendi işleminde kurum satırını `FOR UPDATE` kilitleyip rolü ve kurum durumunu yeniden okuyor; az önce düşürülen rol yazamıyor. Aynı kilit, slug çakışma kontrolünü ve bot sayısı sınırını yarışsız yapıyor.
- **Kurum başına 50 bot:** kötüye kullanıma ve maliyete karşı üst sınır (`MAX_BOTS_PER_INSTITUTION`). Aşımda 409 `bot_limit_reached`. Değer gerekirse karar kaydıyla değişir.
- **Metin alanları:** NFC'ye normalize ediliyor ve kırpılıyor. Kontrol, görünmez ve yön karakterleri (ING-024 listesi) reddediliyor, çünkü ad panelde ve widget'ta görünüyor ve yön karakteriyle sahte ad üretilebilir. Çok satırlı alanlarda satır sonu ve sekme serbest; CRLF ve CR, LF'ye çevriliyor. Sıfır genişlikli birleştirici (ZWJ) emoji dizilerinde de reddediliyor (ING-024 listesinde); atanmamış kod noktaları da reddediliyor.
- **Slug:** küçük harf ASCII sözcükler, aralarında tek tire (`[a-z0-9]+(-[a-z0-9]+)*`), en çok 63 karakter, kurum içinde tekil. Kullanıcının seçtiği slug çakışırsa 409 `slug_taken`. Verilmezse addan Türkçe uyumlu türetiliyor (`İ→i`, `I→ı→i`, ç/ğ/ö/ş/ü katlaması); Latin harfi ya da rakamı olmayan adlarda `bot`. Türetilen slug çakışırsa numaralanıyor (`-2`, `-3`…), yani geçerli bir ad hiçbir zaman slug yüzünden reddedilmiyor.
- **Ayarlar (bugün):** `announcement_ttl_days` (1–3650, varsayılan 180, ING-071) ve `contact_info`. Güncelleme mevcut `settings` nesnesine birleştiriliyor; başka servislerin anahtarları korunuyor. Okurken beklenmeyen değerler varsayılana düşüyor. `top_k`, tonlama ve paylaşımlı koleksiyonlar üretim davranışını değiştirdiği için RAG (M4) ve ING-111 ile geliyor.
- **Silme şimdilik eşzamanlı:** bot satırı silinince kaynaklar, belgeler, sürümler, chunk'lar ve işler FK kademesiyle gidiyor. Bugün nesne deposunda dosya yok. Dosyalar geldiğinde (#34, #36) silme bir `delete` işine dönüşmeli ve depodaki dosyaları da kaldırmalı. Bu, #45'in kabul maddesi.
- **Destek:** `GET /platform/api/support/institutions/{id}/bots`, `metadata` izniyle; bot üst bilgisi `metadata` kapsamında (karar 2026-12-07).

## Alternatifler
- *`DELETE` + başlıkta onay:* gövdesiz `DELETE` istemci ve vekil sunucu farklarına açık. Üye çıkarma ile tutarlılık için `POST …/delete` seçildi.
- *Sınırsız bot:* her bot embedding ve depolama maliyeti taşıyor; sınır kurum bütçesinden (SEC-063) bağımsız, ucuz bir ilk savunma.

## Sonuçlar
- Denetim kaydı `bot.updated` metadata'sı değişen her alan için bir anahtar taşıyor (`{"name": true, …}`); metadata belirteç sınırı (64 karakter) aşılamıyor.
- İzolasyon taraması `bot_id` path parametresini kanarya botla kapsıyor; her kiracıda iki bot var, bot listeleri de imleç testine giriyor.
