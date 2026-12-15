# llm-output — what the model says and how it is rendered

## Invariants
- Sentence-buffered streaming; each sentence passes canary, n-gram leak, PII and grounding checks before it is sent (RAG-094, SEC-020…023).
- Server sanitizer: allowed Markdown subset only, no images, no raw HTML; links only to source URLs and verified institution domains over https (SEC-024, 025).
- Client renders only through `lib/safeHtml.ts` (builds DOM nodes from the Markdown subset, never parses HTML; allowlisted elements) (SEC-026).
- LLM output is never used as URL, SQL, filter or file path.

## Check the diff
- New output channel (API JSON, email, panel view) → same sanitizer + guard.
- Citation handling → ids validated against provided sources.
- Any rendering change → XSS fixtures still blocked.

## Known and accepted
- `replace` may retract already-shown sentences; this is intended (RAG-102).
