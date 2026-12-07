# 005 — Varsayılan-reddet rota tablosu ve property API testi

- **GitHub:** #5 · **Status:** open · **Milestone:** M1 · **Labels:** area:security, type:test
- **Spec:** SEC-001, CON-027, CON-031

## Goal
`test_route_auth_table.py` (her rota bağımlılık ya da `# PUBLIC ENDPOINT:`), `test_property_api.py` (OpenAPI'deki her uca Hypothesis; 500 yok).

## Acceptance
- İşaretsiz kimliksiz bir fixture rotası testi kırmızı yapar.
- Yeni uç property testine kendiliğinden girer.
