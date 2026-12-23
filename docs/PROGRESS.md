# Progress (2026-12-23)

DONE: M1-M8; G1 admin UI (teams, keys and revoke, budgets including token budget, policies, prompts, evals with schema compliance, shadow report, traces); G3 shadow traffic; bonus MCP server, A/B routing, Hindi PII; compatibility gaps closed (unsupported parameters and unusable JSON schemas return 400); structured request log; queue backlog metrics; caps for public eval hooks; demo seed data, [DEMO.md](DEMO.md), k6 script; CI on GitHub with a Docker Compose smoke test (including a refund conversation); review and QA rounds with fixes ([QA-REPORT.md](QA-REPORT.md), [TEST-ROUNDS.md](TEST-ROUNDS.md), [AUDIT.md](AUDIT.md)).
IN PROGRESS: deployment and checks against it.
FAILED: G2 p95 < 50 ms at 50 streams (CI run: 99.7 ms with k6, 119.6 ms with loadtest.py; see README).
BLOCKED / OPEN: see [BLOCKERS.md](BLOCKERS.md).
TESTS: CI run 51329991677 (commit df2c0b0) passed: tests job 305 passed (mock providers), Docker Compose job passed. The earlier run 51326690652 (commit e4e1907, 303 passed) passed too; the load figures quoted are from it. Real Gemini and Groq, locally on 2026-12-23: chat, streaming, tools, JSON schema, fallback both ways, semantic cache and the refund agent passed.
DEPLOYMENT:
- Gateway: https://gateway-production-126bebdb.up.railway.app (`POST /v1/chat/completions`, `GET /api/eval/providers`)
- Control API and admin UI: https://control-production-5daa0592.up.railway.app (needs the admin token); MCP at `https://control-production-5daa0592.up.railway.app/mcp`
- Refund agent: https://refund-agent-production.up.railway.app (`POST /chat`, needs its bearer token)
- Tokens are shared privately, never in this repository.
Checked on 2026-12-23 against these URLs with real Gemini and Groq: chat, streaming, tool calls, JSON schema, chaos fallback for both providers (plain and streaming), semantic cache (paraphrase hits, different question and other team miss), blocked topic, per-key RPM 429, budget 429, PII redaction in the reply and the trace, bad key 401, dashboard stats, refund agent creating a refund, an eval of two prompt versions on two models with promotion, `spend_by_team` over MCP, and the admin UI loading (page load only).
On Railway (Linux, 8 logical CPUs, 8 gateway workers, mock provider with 100 ms delay, 50 streams, 500 requests, 0 errors in every run), with request logging off, **overhead p95 was under 50 ms in 7 of 20 runs**; the median of the 20 p95 values was about 122 ms and the range 21-546 ms. The target is therefore **not reliably met** there. Every run: [docs/loadtest-railway.md](loadtest-railway.md).
Repository: https://github.com/mayankpuvvala/tomato
NEXT: fill in the deployment results; measure the load target with several gateway workers.
