# LLM kesintisi

**Seviye:** P2 (cevaplar kaynak listesine düşer); kesinti saatlerce sürüyor ya da güvenlik gerekçesiyle LLM'i kapatmak gerekiyorsa karar P1 sorumlusunda. Alarm: `LlmCircuitOpen`, `SlowFirstToken` (`alarmlar.md`).

## Belirti

- Kullanıcılar "kaynak listesi" cevapları görüyor; izlerde `llm_circuit_open`, `llm_unavailable` bayrakları.
- `deploy/compose.sh logs --since 30m api | grep -E "llm_|circuit"`.

## Adımlar

1. İzlerdeki bayrağa göre ayır (`llm_<tür>`, `ProviderErrorKind`):
   - `llm_auth`, `llm_bad_request`: anahtar ya da istek; `llm_call_failed … status=` satırına bak.
   - `llm_rate_limited`: sağlayıcının kotası/hız sınırı.
   - `llm_timeout`, `llm_unavailable`: sağlayıcı kesintisi; durum sayfasına bak.
   - `llm_quota`: sağlayıcı değil, **bizim** token defterimiz: ya bütçe doldu (`maliyet-patlamasi.md`) ya da defter okunamıyor (Redis yok). Ayırmak için `GET /health/deep` (iç ağdan) Redis'i kırmızı gösteriyorsa `redis-kaybi.md`.
2. **Anahtar / sağlayıcı kotası:** `.env` → `GEMINI_API_KEY` geçerli mi, faturalandırma ve kota açık mı? Değiştirdiysen `deploy/compose.sh up -d api worker` (secret'ı loga ya da sohbete yazma).
3. **Kesinti:** devre kesici kendiliğinden açılıp kapanır; bekle. Uzun sürecek ya da yük yaratıyorsa platform yalnız-arama modunu aç (`README.md` → acil durdurma). Açıkken hiçbir LLM çağrısı yapılmaz: soru yeniden yazımı, genişletme, cevap üretimi ve yayın kapısı koşuları durur (kapı koşusu `provider_failed` ile biter, sonra yeniden başlatılır).
4. Bitince anahtarı kapat; `justbot_rag_answers{outcome}` panelinde normal cevap oranının döndüğünü gör.

## Sonra

- 2 saatten uzun sürdüyse P2 olay kaydı. Kesinti boyunca cevap kalitesi ölçülmez; yayın kapısı koşuları yeniden yapılır.
