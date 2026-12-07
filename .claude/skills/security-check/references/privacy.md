# privacy — PII, KVKK, retention, logging

## Invariants
- End-user text masked before embedding, LLM, logs, storage, cache, traces (SEC-030, 031).
- Masked conversations deleted after 90 days (institution may shorten); user can delete own conversation (SEC-132, 133).
- Platform staff see no conversations without a time-limited, audited grant (SEC-050, 051).
- Central log redaction; IPs hashed; no user text in logs or metric labels (OPS-030, 032).
- Only masked text and public institution content go to external providers (SEC-134).

## Check the diff
- New field storing user text → masked; covered by retention job.
- New log/metric → no personal values, no high-cardinality user ids.
- New export → Owner only, re-auth, audited.

## Known and accepted
- Name masking (NER) is SHOULD until evaluated.
