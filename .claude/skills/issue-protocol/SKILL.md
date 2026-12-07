---
name: issue-protocol
description: How to open, size, track and close issues for justbot. Use when planning work, splitting a spec into tasks, or closing work.
---

# Issue protocol

- One issue = one deliverable that fits in one PR (split bigger work). Title in Turkish or English, imperative.
- Body: **Spec refs** (requirement ids), **Goal**, **Acceptance** (copied from the spec's Kabul lines, each becomes a test), **Out of scope**, **Notes**.
- Labels: `area:<backend|ingestion|rag|security|api|widget|panel|eval|ops>`, `type:<feat|fix|chore|spec>`, `live-test` when the work changes RAG behaviour.
- Issues live on GitHub (`gh issue create -R ahmetemircengiz1/justbot`, milestone per roadmap stage). `docs/issues/` is an archive of the pre-GitHub files only.
- Claude does not open finding/idea issues without the user's approval; it proposes them in the session.
- Close with a comment: PR link, what was verified (commands), follow-ups opened.
