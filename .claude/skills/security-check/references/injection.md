# injection — SQL, prompt injection (direct and indirect)

## Invariants
- SQL only with bound parameters; no string-formatted SQL (gate R-SQL).
- Prompt layers: system rules, `<sources>` escaped and marked as data, `<question>` (RAG-090).
- Content injection scan before indexing; flagged chunks are quarantined until reviewed (ING-040, 041).
- Input guard patterns versioned; high-confidence attacks go to j5 without an LLM call (SEC-011).

## Check the diff
- New text that enters a prompt → escaped and placed inside a data tag.
- Prompt change → new versioned file; security set run offered (skill eval-run).
- New ingestion path → passes the content scan; hidden HTML elements stripped (ING-023).

## Known and accepted
- Pattern lists cannot catch every paraphrase; output guard and grounding checks are the backstop.
