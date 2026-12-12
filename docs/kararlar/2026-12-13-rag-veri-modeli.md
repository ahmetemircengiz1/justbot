# RAG veri modeli: konuşma, mesaj, iz ve yazım sözlüğü

- **Tarih:** 2026-12-13
- **Durum:** kabul edildi
- **İlgili:** Spec 01 §5.3–5.4, ARC-031, ARC-032, RAG-001, RAG-020, RAG-031; issue #60; migration 013

## Bağlam

M4'ün arama ve üretim adımları konuşma hafızasına, iz kaydına ve botun yazım sözlüğüne ihtiyaç duyuyor. Spec 01 tabloları tanımlıyordu, ama üç ayrıntı açıktı:

- `widget_id`'nin bağlanacağı widget tablosu henüz yok (M6).
- 30 dakikalık hareketsizlik kuralı için konuşmada bir zaman alanı gerekiyor.
- Sözlüğün içerik değişince nasıl güncel tutulacağı belirsizdi.

## Karar

- **Dört kiracı tablosu:** `conversations`, `messages`, `query_traces`, `bot_vocabulary`.
  - RLS zorlanıyor. Üst kayda bileşik `(üst, kurum)` FK ile bağlanıyor, böylece bir kurumun satırı başka kurumun botuna ya da konuşmasına bağlanamıyor.
  - Bot silinince hepsi siliniyor.
- **`widget_id`:** şimdilik FK'siz bir sütun. Widget tablosu M6'da gelince FK eklenecek.
- **Yetkiler:**
  - Mesaj, iz ve konuşma app rolü için yalnızca SELECT ve INSERT. Ne UPDATE ne DELETE var.
  - Konuşmada yalnızca `last_activity_at` güncellenebiliyor.
  - Süresi dolanları bakım rolü siliyor; bot silinince satırlar cascade ile gidiyor.
- **Bot tutarlılığı:** mesaj, konuşmasının botunu; iz de mesajının botunu taşıyor. İkisi de bileşik FK ile zorlanıyor, böylece bot bazlı maliyet ve kalite raporları botları karıştıramıyor.
- **Veritabanı kısıtları:**
  - mesaj ≤ 8000 karakter;
  - `refusal_reason` yalnızca asistan mesajında ve sabit bir listeden;
  - iz alanlarının türleri ve sınırları.
- **Yazım sözlüğü:** botun **aranabilir** chunk'larının `tsv_folded` terimleri (aktif, süresi dolmamış ya da sabitlenmiş). Her terim için onu taşıyan chunk sayısı tutuluyor; 3–64 karakter, saf sayılar hariç.
  - **İçerik işlemi yalnızca sürümü artırıyor.** İçerik değiştiğinde (sürüm indekslenince, belge silinince, inceleme kararı aranabilirliği değiştirince) `content_changed`, botun `content_version`'ını artırıyor.
  - **Worker sözlüğü sonradan kuruyor.** `bots.vocabulary_version` geride kalan botları gösteriyor; worker dakikada bir bunların sözlüğünü yeniden kuruyor.
    - Peş peşe değişiklikler (bin belgelik bir tarama) tur başına tek bir yeniden kurmaya düşüyor.
    - Yeniden kurma bot satırını tutmuyor; aynı botun yeniden kurmaları bir advisory kilitle sıralanıyor.
    - Kurma sırasında gelen bir değişiklik sürümü geride bırakıyor ve bir sonraki turda işleniyor.
  - **Botları listeleyen fonksiyon dar tutuldu.** Kurumlar arası listeleme `stale_vocabularies` (SECURITY DEFINER) ile yapılıyor ve yalnızca kimlik döndürüyor. Sahip rolü için tanımlanan politika da yalnızca geride kalan botları okuyabiliyor.
- **Kilit sırası:** içeriği değiştiren her işlem önce bot satırını kilitliyor (`FOR NO KEY UPDATE`), ancak sonra belge, kaynak ve chunk satırlarını. Bot silme de önce botu kilitleyip cascade ile aşağı indiği için ikisi kilitlenmeye (deadlock) giremiyor. Bu testle doğrulandı.
- **Kurum kilidi `FOR NO KEY UPDATE`:** editör yollarının kurum satırı kilidi (`BotService._lock`) artık `FOR UPDATE` değil, `FOR NO KEY UPDATE`. Yazarları birbirinden ve kurum durum değişikliğinden (`FOR UPDATE`) yine ayırıyor. Ama FK denetimlerinin aldığı `KEY SHARE` kilidini engellemiyor. Böylece bot satırını bekleyen bir editör, aynı kurumda chunk ekleyen bir indekslemeyi kilitlenmeye sokmuyor. Bu, code review 2. turunun bulgusuydu; testle doğrulandı.
- **İnceleme kararı artık `content_version`'ı artırıyor:** yalnızca chunk'ın aranabilirliği değiştiğinde. Bu ARC-032'nin daha önce eksik kalan bir parçasıydı; olmasaydı önbellek eski cevabı vermeye devam ederdi.
- **Takip:** kaynak devre dışı bırakma ve duyuru süresi dolumu gibi aranabilirliği değiştiren yeni yollar `content_changed` çağırmalı. Sözlük, iki değişiklik arasında süresi dolan bir duyurunun terimlerini bir sonraki kuruluşa kadar tutabilir. Zararı küçük: düzeltme sorguya yalnızca bir OR terimi ekler ve özgün terim kalır.

## Alternatifler

- **Sözlüğü içerik işleminin içinde, bot kilidi altında yeniden kurmak** (ilk taslak): her indekslemede tüm chunk'lar baştan taranır. Büyük botlarda iş miktarı belge sayısının karesiyle büyür ve inceleme kararları bekler. Kod incelemesi bunu yakaladı; reddedildi.
- **Sözlüğü artımlı güncellemek** (sürüm başına ekle/çıkar): hızlı, ama sürüm değişimi, inceleme ve silme yollarının her birinde ayrı sayaç mantığı gerekir ve kolayca sapar. Reddedildi.
- **Sözlüğü arama anında `ts_stat` ile hesaplamak:** her sorguda tüm chunk'ları tarar ve gecikme bütçesini aşar. Reddedildi.

## Sonuçlar

- Yazım düzeltmesi içerik değişikliğinin en çok ~1 dakika gerisinde kalıyor. Yeniden kurma süresi M12 yük testinde ölçülecek.
- 90 günü dolan konuşmaların silinmesi bakım işi olarak M11'de (OPS) eklenecek.
