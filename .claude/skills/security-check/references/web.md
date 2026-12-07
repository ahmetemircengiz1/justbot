# web — headers, CSP, CORS, cookies, iframe, postMessage

## Invariants
- Hosted chat CSP `default-src 'none'` + per-widget `frame-ancestors`; panel `frame-ancestors 'none'`; no inline scripts (SEC-100, 101).
- HSTS, nosniff, Referrer-Policy, Permissions-Policy, COOP on every response.
- CORS allowlist = chat origin + panel origin; `sk_` endpoints have no CORS (SEC-102).
- postMessage: exact origin match both ways + schema validation; iframe sandbox; widget.js with SRI (SEC-103).
- Errors are `problem+json`, generic, with request id; `/docs` off in prod (SEC-104).

## Check the diff
- New page/route → CSP and headers applied; no `unsafe-inline`/`unsafe-eval`.
- New cookie → `__Host-`, HttpOnly, Secure, SameSite=Strict.
- New message type → schema + origin check on both sides.

## Known and accepted
- Non-browser clients can spoof Origin; `pk_` protection relies on limits, budgets and Turnstile (SEC-092).
