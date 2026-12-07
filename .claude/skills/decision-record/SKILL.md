---
name: decision-record
description: Write a decision record for architectural, product, threshold or hard-to-reverse decisions, including spec changes. Use when a decision is made or a spec rule changes.
---

# Decision record

When: architecture, product scope, security trade-offs, evaluation thresholds, model/prompt version changes, routing policy versions, any spec change.

File: `docs/kararlar/YYYY-MM-DD-<slug>.md` (Turkish). Required headings (the gate checks them):

```markdown
# <Kısa başlık>

- **Tarih:** YYYY-MM-DD
- **Durum:** önerildi | kabul edildi | yerini aldı: <dosya>
- **İlgili:** Spec NN §x, gereksinim kimlikleri, issue/PR

## Bağlam
Problem ve kısıtlar, kanıt (ölçüm, komut).

## Karar
Tek paragraf, net.

## Alternatifler
Değerlendirilen seçenekler ve neden seçilmedi.

## Sonuçlar
Ne değişir, riskler, geri alma yolu, takip işleri.
```

A decision that changes a spec updates the spec in the same PR.
