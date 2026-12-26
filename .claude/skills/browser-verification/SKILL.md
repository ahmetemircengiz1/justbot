---
name: browser-verification
description: Check the panel and the widget in a real browser on localhost. Use after UI changes in panel/ or widget/, or when a bug report needs to be reproduced visually.
---

# Browser verification (localhost only)

Never point the browser at staging or production, and never enter real credentials. Test accounts and keys are created locally for the session.

1. **Stack**: `.env` from `.env.example` (README "Yerel yığın"), then `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build`; `curl -s http://127.0.0.1:8000/health` → `{"status":"ok"}`. Stop with `docker compose down` (never `-v`, never `prune`).
2. **Panel** (`docs/runbooks/panel-yerel.md`): build first (`npm --prefix panel ci --ignore-scripts && npm --prefix panel run build`, the output is committed). Set `PUBLIC_PANEL_ORIGIN=http://localhost:8000`, open `http://localhost:8000/admin/`. Create a local test account with `python backend/manage.py invite …`; TOTP setup is mandatory at first login.
3. **Widget**: `npm --prefix widget run build`; create a widget in the panel, add the local test page's origin to its allowed sites, and embed the snippet from `docs/runbooks/widget-gomme.md` in a local HTML file served from that origin.
4. **What to check**
   - The flow the change touched, both languages (TR/EN), keyboard only, and with a narrow window.
   - Console: no CSP violations, no errors (`read_console_messages` filtered by pattern).
   - Network: no request to an origin outside the allowlist; cookies `__Host-`, `Secure`, `SameSite=Strict`.
   - Accessibility: axe has no serious findings (the widget tests already run axe; repeat by hand for new screens).
5. **Record**: screenshots or a short GIF of the checked flow in the PR (`## Test`), with what was checked and on which browser.

Do not trigger browser dialogs (alerts/confirms); do not click destructive controls on real data; stop and ask if the page does not respond after two or three attempts.
