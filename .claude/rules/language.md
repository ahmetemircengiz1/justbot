---
paths:
  - "backend/**"
  - "parser/**"
  - "reranker/**"
  - "panel/src/**"
  - "widget/src/**"
  - "eval/**"
  - "scripts/**"
---

# Dil kuralı (CON-020, CON-021)

- Uygulama kodu **tamamen İngilizce**: tanımlayıcı, dosya adı, yorum, docstring, log, metrik, test adı, API yolu, kapı mesajı, dal, commit.
- Log biçimi `event_name key=value` (`logger.warning("rerank_timeout bot_id=%s ms=%d", bot_id, ms)`); yapılandırılmış JSON çıktıda alan olur.
- Türkçe yalnızca: kullanıcıya görünen metin (`backend/app/i18n/`, `panel/src/i18n/`, `widget/src/i18n/`; TR + EN birlikte), `docs/`, `CHANGES.md`, `.claude/rules/`.
- String değerlerinde Türkçe karakter serbesttir (normalizasyon tabloları, test verisi); **yorum ve docstring'de** değil. Kapı (`R-LANG`) yorum/docstring/log mesajındaki Türkçe harfi bloklar.
- Kodda Türkçe gören ajan, dokunduğu dosyada onu İngilizceye çevirir (davranış değişmeden).
