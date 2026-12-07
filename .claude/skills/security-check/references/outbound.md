# outbound — external HTTP, providers, crawler

## Invariants
- All outbound HTTP via `services/http.py`: host allowlist, no redirects, timeouts, size caps, keys in headers (SEC-080).
- Crawler: verified domains only, private/reserved ranges blocked for every resolved address, connection pinned to the resolved IP, manual redirects (≤5) re-checked per hop, http/https on 80/443 only, no cookies (SEC-081, ING-080).

## Check the diff
- New provider/host → added to the allowlist explicitly; fake provider exists for tests.
- Any URL derived from user input, documents or LLM output is never fetched by the API process.
- SSRF tests extended for new code paths.

## Known and accepted
- The crawler is the single audited exception to the allowlist.
