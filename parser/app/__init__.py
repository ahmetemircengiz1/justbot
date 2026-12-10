"""parser-sandbox: parses untrusted documents in isolation (ARC-010, ING-012, SEC-110).

Decision record docs/kararlar/2026-12-11-parser-sandbox.md. The supervisor
(`app.server`) takes one job at a time from the worker over the sandbox's
internal network; each document is parsed by a fresh child process
(`app.child`) under memory, CPU, file and time limits.
"""
