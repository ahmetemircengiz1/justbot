# auth — admin identity, sessions, 2FA, API keys

## Invariants
- No public signup; invite-only, `.edu.tr`/allowed domain email verified (SEC-040, 041).
- Argon2id, 12–128 byte passwords, rejected not truncated; Argon2 concurrency bounded (SEC-042).
- TOTP mandatory, replay-protected, recovery codes hashed; re-auth for sensitive actions (SEC-044, 045).
- Access 15 min, refresh rotates every use, reuse revokes the family; `__Host-`, HttpOnly, Secure, SameSite=Strict (SEC-046, 047).
- Keys HMAC-hashed with pepper, shown once, prefix only in UI/logs (SEC-090, 091).

## Check the diff
- New login/token path validates signature, expiry, revocation; errors are generic.
- No token, key, TOTP secret or password reaches logs, errors, responses.
- Session/key lookups are constant-time comparisons on hashes.
- Sensitive action added → re-auth dependency present.

## Known and accepted
- SSO not in v1.
