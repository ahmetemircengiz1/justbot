---
paths:
  - "backend/app/services/rag/**"
  - "backend/app/services/guard/**"
  - "backend/app/services/ingestion/**"
  - "backend/app/prompts/**"
  - "backend/app/providers/**"
  - "eval/**"
---

# RAG kuralları (Spec 02, 03, 06)

- **Uydurma yok (P2):** cevap yalnız sağlanan kaynaklardan; her cümlede `[S#]`; kaynakta olmayan sayı/tarih → `replace` ile geri çekme (RAG-100…102). Bu kontrolleri zayıflatan değişiklik karar kaydı ister.
- **Prompt'lar kod gibi:** `backend/app/prompts/<ad>.v<N>.md`; değişiklik = yeni sürüm dosyası, eskisi silinmez; çalışan sürüm izde (CON-028).
- **Model kimlikleri** tam sürümle sabit; `-latest` yok (kapı `R-MODEL`). Model/prompt değişikliği OPS-024'e tabidir.
- **Sağlayıcılar portların arkasında** (`providers/`): kod doğrudan SDK çağırmaz; her portun `Fake*` uygulaması var.
- **Eşikler kodda sabit değil:** `config.py` / bot ayarı; kalibrasyon Spec 06 ile, değişiklik karar kaydıyla.
- **Önbellek anahtarı** bot + içerik sürümü + prompt sürümü + model + dil içerir; kiracılar arası paylaşım yok.
- **Her aşama izlenir** (`query_traces`, maskeli) ve süresi metrik olarak yayınlanır (RAG-001).
- **Canlı test sorusu:** bu dosyalardan birine dokunan değişiklik bitince kullanıcıya "Canlı testleri koşmak ister misiniz?" (skill `eval-run`); PR'da `## Live test`.
- **Değerlendirme hijyeni:** kilitli test seti (`eval/golden/locked/`) yalnız final raporu ve büyük karşılaştırma deneyinde okunur; DOE ve CI dev setiyle çalışır (EVL-005).
