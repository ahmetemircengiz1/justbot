# uploads — files, parsers, OCR

## Invariants
- Read only after auth+role, streamed, size/page caps enforced while streaming (ING-010).
- Type from bytes; allowed: PDF, DOCX, TXT, MD, HTML; ZIP bomb caps; macro docs rejected (ING-011).
- Parsing only in the network-less sandbox with time/memory limits (ING-012, ARC-010).
- Stored under random keys; user file names are display metadata only (SEC-070).

## Check the diff
- New format/parser → sniff + caps + property test with random bytes.
- No parser library with AGPL/GPL licence.
- Errors map to the fixed error codes; no stack traces or paths leak (ING-120).

## Known and accepted
- OCR quality on poor scans is a quality issue, reported to the admin, not a security issue.
