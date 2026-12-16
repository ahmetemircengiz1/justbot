# Elle yayınlama ve duraklatma (yayın kapısından önce)

- **Tarih:** 2026-12-17
- **Durum:** Kabul
- **İlgili:** Spec 05 §1 ve §6.1 (Bot ayrıntısı › Yayın, "Owner için gerekçeli aşma"), Spec 06 §7, SEC-002, SEC-045, API-060, ARC-042; issue #107

## Bağlam
Sohbet yalnız `status = 'published'` botlara cevap veriyor (`services/chat/service.py`, `services/widgets/service.py`), ama bir botu yayına alacak uç yoktu; yayın kapısı (ölçümlü) M8'de geliyor. Demo ve ilk kurumlar için bir botu açıp kapatmanın denetlenebilir bir yolu gerekiyor. Spec 05 §6.1, Owner için gerekçeli aşmayı zaten öngörüyor.

## Karar
- **Uçlar:** `POST …/bots/{bot}/publish` ve `…/pause`, gövde `{"reason": "…"}` (10–500 karakter; NFC, kırpma, kontrol/görünmez/yön karakteri yok, çok satır serbest). `GET …/bots/{bot}/status-changes` en yeni 20 değişikliği her üyeye gösteriyor.
- **Geçişler:** yayınlama taslak ya da duraklatılmış bottan, duraklatma yayındaki bottan. Aynı duruma geçiş ve taslağa dönüş yok: 409 `invalid_transition`. Yayınlama `published_version`'ı o anki `content_version`'a sabitliyor (M8 kapısı aynı alanı kullanacak).
- **Yetki:** yalnız Owner. Yayınlama son 10 dk TOTP istiyor (SEC-045: yayına almak geri dönüşü zor, kurum adına konuşan bir botu açıyor). Duraklatma istemiyor: yalnız yayından kaldırıyor ve olay anında hızlı olmalı. Rol, kurum satırı kilidi altında işlemin içinde yeniden okunuyor.
- **Gerekçe ayrı tabloda:** denetim kaydı metadata'sı kullanıcı metni taşımıyor (`audit/safety.py`). Gerekçe, içerik sürümü ve yapan (`usr_` kimliği) `bot_status_changes`'ta (migration 020; zorunlu RLS, uygulama rolü yalnız SELECT/INSERT: kayıt değiştirilemiyor). Denetim zincirine `bot.published`/`bot.paused` olayı `{"from": <önceki durum>, "manual": true}` ile yazılıyor. Gerekçe personel metni, son kullanıcı girdisi değil; maskelenmiyor (SEC-030 son kullanıcı girdisi için).
- **`top_k` ayarı:** `settings.top_k` 4–10 (ARC-042; RAG hattı zaten `top_k_for` ile okuyordu, artık panelden değiştirilebiliyor). `null` platform varsayılanına döndürüyor ve anahtarı satırdan siliyor. Değişince önbellekteki cevaplar emekliye ayrılıyor (`content_changed`), çünkü cevabın dayandığı parça sayısı değişiyor.
- **Ton ayarı ertelendi:** cevap prompt'unu değiştirdiği için yeni prompt sürümü ve canlı değerlendirme istiyor (rag kuralı, CON-040); kullanıcıya sorulacak.

## Alternatifler
- *Yayın kapısını beklemek:* demo ve ilk kurum M8'e kadar hiç cevap veremezdi.
- *Gerekçeyi denetim metadata'sına koymak:* metadata yalnız kısa belirteç alıyor; serbest metin zincire girerse silinemez ve kişisel veri taşıyabilir.
- *Duraklatmaya da taze TOTP:* olay anında yanlış cevap veren botu kapatmayı yavaşlatırdı; duraklatma yalnız güvenli yöne gidiyor.

## Sonuçlar
- M8 kapısı geldiğinde "Yayınla" kapı geçtiyse gerekçesiz, geçmediyse bu uçla gerekçeli aşma olarak kalacak; `bot_status_changes` kapı sonuçlarının yanında geçmişi tutar.
- İzolasyon testi `bot_status_changes`'a kanarya satırı ekliyor; yeni uçlar kiracı taramasına kendiliğinden giriyor.

## Ek inceleme 1 (code review, 1. tur)

- **Yayınlama, kaydedilmemiş ayar düzenlemelerini siliyordu.** Ayarlar formu `updated_at`'e bağlıydı; yayınlama da `updated_at`'i değiştirdiği için form yeniden kuruluyordu. Form artık yalnız gösterdiği alanların (ad, kısa ad, açıklama, konu profili, örnek sorular, diller, ayarlar) değişince yeniden kuruluyor; yayın/duraklatma taslağa dokunmuyor ve eski "Kaydedildi" bildirimini kaldırıyor. Başka bir üyenin kaydı formu sunucudaki hâline döndürür (bilinçli: sunucu doğrusu).
- **Uzunluklar farklı sayılıyordu.** zod `.max()` ve tarayıcının `maxLength`'i UTF-16 birimi sayıyor, sunucu kod noktası; 61+ emojili bir ad bot listesini kırıyordu. Cevap şemaları artık uzunluk denetlemiyor (sınır sunucunun), form şemaları kod noktası sayıyor (`codePoints`), `maxLength` öznitelikleri kaldırıldı.
- Testler: `bots.test.tsx` "review round 1". Üç değişiklik tek tek geri alınınca kırılıyor.
