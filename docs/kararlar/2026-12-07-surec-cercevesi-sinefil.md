# Süreç çerçevesi: sinefil kuralları uyarlandı

- **Tarih:** 2026-12-07
- **Durum:** kabul edildi
- **İlgili:** Spec 00 §7, Spec 07 §11

## Bağlam
Kullanıcı, diğer projesindeki (sinefil) katı kural çerçevesinin bu projede de uygulanmasını istedi: "katı kurallar bizim adımlarımızı güvenli atmamıza yarar".

## Karar
Kural kapısı (`scripts/check_rules.py`) üç katmanda (Claude kancası, pre-commit, CI); PR review gate taban dalın kopyasından; path-scoped `.claude/rules`; diff bazlı `security-check` skill'i ve sınıf referansları; property test zorunluluğu; karar kayıtları; kilitli changelog. RAG'e özgü eklemeler: sürümlü prompt dosyaları, `-latest` model yasağı, `## Live test` bölümü ve canlı testlerin otomasyon dışı tutulması.

## Alternatifler
- Sinefil çerçevesinin tamamı — Mac runner/CI kuyruğu/bekçi, iOS eşitliği, TestFlight ve 4 kişilik sahiplik bu projeye uymadığı için alınmadı.
- Yalnızca CI ile zorlama — yerel geri bildirim gecikir; reddedildi.

## Sonuçlar
- `code-catalog`, `project-brain`, `release`, `browser-verification`, `planner` skill'leri ilgili kod oluştukça eklenecek (OPS-091).
- Kural değişikliği: kural dosyası + `check_rules.py` + kilit testi aynı PR'da.
