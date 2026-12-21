# Maliyet patlaması

**Seviye:** P2 (bütçe/maliyet anomalisi). Belirti: kurumlara bütçe uyarı e-postaları, `justbot_llm_tokens` panelinde sıçrama, platform günlük bütçesinin dolması (`quota_platform_warning` log satırı), kullanım raporunda olağan dışı gün.

## Teşhis

1. Panel → Gösterge → "Bot bazında kullanım ve maliyet" (saatte bir hesaplanır): hangi kurum, hangi bot, hangi gün? Soru sayısı mı arttı, soru başına token mı?
2. Soru sayısı arttıysa: kötüye kullanım mı (aynı abonelikten yoğun istek, `AttackSignalSpike`) yoksa gerçek talep mi (kayıt dönemi)? `deploy/compose.sh logs --since 6h api | grep -E "guard_cooldown_started|limiter_unavailable"` ve Grafana'da 4xx (429) payı.
3. Soru başına token arttıysa: son sürümde prompt/retrieval değişti mi (`query_traces.prompt_version`), önbellek isabeti düştü mü?

## Adımlar

- **Tek bot:** Owner duraklatır, ya da Editor widget soru hakkını daraltır (panel → Widget → kullanım sınırı). Botun günlük bütçesi bot ayarlarındaki `daily_token_budget` ile düşürülür (üst sınır `QUOTA_BOT_DAILY_TOKENS_MAX`).
- **Tek kurum:** kurumun aylık bütçesi düşürülür (`monthly_token_budget`); gerekirse kurum askıya alınır (platform admin).
- **Platform geneli:** `.env` → `QUOTA_PLATFORM_DAILY_TOKENS` düşürülür ve `deploy/compose.sh up -d api worker`; acil durumda platform yalnız-arama modu (LLM kapalı, maliyet sıfıra iner).
- Bütçe dolunca yeni cevap üretilmez, kaynak listesi verilir; bu güvenli varsayılandır.

## Sonra

- Limit sıkılaştırma kalıcı olacaksa karar kaydı (eşikler karar kaydı olmadan gevşetilmez). Olay kaydı.
