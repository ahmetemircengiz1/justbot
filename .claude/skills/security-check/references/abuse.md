# abuse — rate limits, end-user quota, budgets, bots

## Invariants
- Per-widget end-user question quota (N per W hours) is mandatory; IP ceiling 20× for campus NAT (SEC-060, 061).
- Layered sliding-window limits (IP, session, widget, bot, institution, key, global) with 429 + Retry-After (SEC-062).
- Quota ledger reserves tokens before every paid call; budgets at bot/day, institution/month, platform/day (SEC-063).
- Turnstile on widget session creation (SEC-064). Redis down → fail closed (SEC-065).

## Check the diff
- New paid call → goes through the ledger.
- New public or `pk_` endpoint → rate limited.
- Limit changes → tests with a frozen clock.

## Known and accepted
- End-user quota numbers are OPEN-2 (configurable).
