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
  - Mesaj ve iz yalnızca bir kez yazılıyor; app rolünün UPDATE yetkisi yok.
  - Konuşmada yalnızca `last_activity_at` güncellenebiliyor.
- **Veritabanı kısıtları:**
  - mesaj ≤ 8000 karakter;
  - `refusal_reason` yalnızca asistan mesajında ve sabit bir listeden;
  - iz alanlarının türleri ve sınırları.
- **Yazım sözlüğü:** botun **aranabilir** chunk'larının `tsv_folded` terimleri. Her terim için onu taşıyan chunk sayısı tutuluyor; 3–64 karakter, saf sayılar hariç.
  - İçerik her değiştiğinde (sürüm indekslenince, belge silinince, inceleme kararı aranabilirliği değiştirince) `content_changed` aynı işlemde iki şey yapıyor: botun `content_version`'ını artırıyor ve sözlüğü yeniden kuruyor.
  - Bot satırı önce güncellendiği için aynı botta iki yeniden kurma iç içe geçemiyor.
- **İnceleme kararı artık `content_version`'ı artırıyor:** yalnızca chunk'ın aranabilirliği değiştiğinde. Bu ARC-032'nin daha önce eksik kalan bir parçasıydı; olmasaydı önbellek eski cevabı vermeye devam ederdi.

## Alternatifler

- **Sözlüğü artımlı güncellemek** (sürüm başına ekle/çıkar): hızlı, ama sürüm değişimi, inceleme ve silme yollarının her birinde ayrı sayaç mantığı gerekir ve kolayca sapar. Tam yeniden kurma tek bir SQL ifadesi ve her zaman doğru. Reddedildi.
- **Sözlüğü arama anında `ts_stat` ile hesaplamak:** her sorguda tüm chunk'ları tarar ve gecikme bütçesini aşar. Reddedildi.

## Sonuçlar

- Çok büyük botlarda yeniden kurma indeksleme işlemini uzatabilir. Ölçüm M12 yük testinde yapılacak; gerekirse yeniden kurma işlem dışına alınacak.
- 90 günü dolan konuşmaların silinmesi bakım işi olarak M11'de (OPS) eklenecek.
