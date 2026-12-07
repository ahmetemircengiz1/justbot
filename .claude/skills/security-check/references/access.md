# access — authorization and tenant isolation

## Invariants
- Every route has an auth dependency or `# PUBLIC ENDPOINT:` (SEC-001); route table test green.
- Tenant tables: `institution_id NOT NULL`, RLS ENABLE + FORCE, app role without BYPASSRLS (ARC-020, 021).
- Requests set `app.institution_id` via `tenant_session()`; searches also filter `bot_id/institution_id` (ARC-022, 023).
- Authorization from DB rows; foreign ids return 404 (SEC-002). Role matrix SEC-049.

## Check the diff
- New table → RLS policy + grants in the same migration + isolation test extended.
- New query → runs inside a tenant session; no raw SQL bypassing RLS; explicit filters.
- New endpoint → role check matches the matrix; response model has no hidden columns.
- Cache keys include tenant + bot + content version.

## Known and accepted
- Platform maintenance role `justbot_maint` bypasses tenant scope for retention jobs only, audited.
