# Progress (2026-12-23)

DONE: M1-M8; G1 admin UI (API covered by tests; the UI itself has not been opened in a browser); G3 shadow traffic; bonus MCP server, A/B routing, Hindi digit PII; two review rounds with fixes; public repo.
IN PROGRESS: black-box QA pass.
NOT DONE: deployment; CI on GitHub; load target (G2).
FAILED: G2 p95 < 50 ms at 50 streams (measured 399 ms, see README).
BLOCKED: see BLOCKERS.md.
TESTS: 146 passed (mock providers). Real Gemini and Groq: chat, stream, tools, schema on 4 models, cache, chaos both ways, refund agent.
NEXT: BLOCKERS 2 and 3.
