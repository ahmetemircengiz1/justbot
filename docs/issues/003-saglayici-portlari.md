# 003 — Sağlayıcı portları ve fake'ler

- **GitHub:** #3 · **Status:** open · **Milestone:** M1 · **Labels:** area:backend, area:rag, type:feat
- **Spec:** ARC-001, CON-028, CON-032, ING-050

## Goal
`LLMProvider` (akışlı), `EmbeddingProvider` (doküman/sorgu görev türü, 768 + L2-normalize), `Reranker`, `Mailer`, `HumanCheck` portları; deterministik `Fake*` uygulamaları; testte soket seviyesinde dış ağ kilidi.

## Acceptance
- Non-live suite ağ olmadan geçer (ağ çağrısı test hatası verir).
- Fake embedding deterministik ve normalize; fake LLM senaryolu akış (cümleler, hata enjeksiyonu, gecikme) üretebilir.
