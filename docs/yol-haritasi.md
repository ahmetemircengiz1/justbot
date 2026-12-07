# Uygulama yol haritası

Spec v1'in uygulama sırası. Her kilometre taşı issue'lara bölünür (`docs/issues/`). Kapsam daraltılmaz; sıra, bağımlılıklara ve riskin erken görülmesine göre seçildi.

| # | Kilometre taşı | Kapsadığı spec | Çıktı |
|---|---|---|---|
| M0 | Repo iskeleti ve süreç | 00 §7, 07 §11 | Kural kapısı, kancalar, CI, PR gate, kurallar, skill'ler ✅ |
| M1 | Backend çekirdeği | 01 | FastAPI iskeleti, config + zayıf secret reddi, async DB, Alembic baseline, RLS + roller, log redaksiyonu, sağlık uçları, sağlayıcı portları + fake'ler, compose (dev), route auth tablosu testi, property API testi |
| M2 | Kimlik ve kurum yönetimi | 04 §7, 05 §6 | Kurum/kullanıcı/üyelik, davet, e-posta doğrulama, Argon2id, TOTP, oturum rotasyonu, roller, denetim kaydı |
| M3 | Ingestion | 02 §2–6, 12 | Yükleme, sniff, parser-sandbox, OCR, chunking, enjeksiyon taraması, embedding, iş durumu |
| M4 | RAG hattı | 03 | Hibrit arama, yazım toleransı, reranker servisi, cevaplanabilirlik kapısı, prompt v1, cümle tamponlu akış, kaynak doğrulama, önbellek, bozulma modları |
| M5 | Güvenlik katmanları | 04 §4–6, 8 | Giriş muhafızı, canary, çıktı muhafızı, temizleyici, PII maskeleme, limitler, kota defteri, Turnstile |
| M6 | Sohbet kapısı ve widget | 05 §3, 5 | `pk_`, widget oturumu, SSE uçları, widget.js, barındırılan sayfa, UX, erişilebilirlik |
| M7 | Panel | 05 §6 | Tüm panel ekranları |
| M8 | Değerlendirme altyapısı | 06 §2–7 | Golden set üretimi, saldırı seti, koşucu, CI regresyonu, yayın kapısı |
| M9 | Çoklu bot ve yönlendirme | 03 §9, 12 | Bot profilleri, yönlendirme, soru türü sınıflandırıcı, politika tablosu |
| M10 | Tarama ve kurum API'si | 02 §7–11, 05 §4 | Alan adı doğrulama, tarayıcı + SSRF, duyuru yaşam döngüsü, çelişki tespiti, `sk_` API, ortak mevzuat |
| M11 | Operasyon | 07 | Prod compose sertleştirme, Caddy, izleme/alarmlar, yedek + prova, dağıtım hattı, runbook'lar (barındırma kararı OPEN-1 sonrası) |
| M12 | Deneyler ve rapor | 06 §8–12 | DOE, LP + Pareto, yük testi, büyük karşılaştırma, etki tahmini |
