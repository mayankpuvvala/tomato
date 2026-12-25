# Progress (2026-12-25)

DONE: M1-M8; G1 admin UI (teams, keys and revoke, budgets including token budget, policies, prompts, evals with schema compliance, shadow report, traces); G3 shadow traffic; bonus MCP server, A/B routing, Hindi PII; deployment on Railway; public repository.
2026-12-25: traces now record the tool calls a model asked for and the tool results handed back (redacted), shown as "Tool steps" in the trace view (`tests/test_tool_trace.py`).
G2 (p95 < 50 ms at 50 streams): met in 38 of 40 runs on temporary Railway copies with a mock provider; not measured on the live gateway; CI and laptop runs miss it. See [loadtest-railway.md](loadtest-railway.md).
OPEN: see [BLOCKERS.md](BLOCKERS.md).
CHECKS: CI passes (tests and Docker Compose jobs). The Compose stack was also built and smoke-tested on a Windows laptop. On the live URLs with real Gemini and Groq, the contract, fallbacks, limits, guardrails, traces, refund agent, an eval of two prompt versions on two models, and Hindi spoken-digit phone redaction passed.
DEPLOYMENT:
- Gateway: https://gateway-production-126bebdb.up.railway.app (`POST /v1/chat/completions`, `GET /api/eval/providers`)
- Control API and admin UI: https://control-production-5daa0592.up.railway.app (needs the admin token); MCP at `https://control-production-5daa0592.up.railway.app/mcp`
- Refund agent: https://refund-agent-production.up.railway.app (`POST /chat`, needs its bearer token)
- Tokens are shared privately, never in this repository.
Repository: https://github.com/mayankpuvvala/tomato
History: [QA-REPORT.md](QA-REPORT.md), [TEST-ROUNDS.md](TEST-ROUNDS.md), [AUDIT.md](AUDIT.md) are dated records of earlier states.
