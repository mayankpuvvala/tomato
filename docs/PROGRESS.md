# Progress (2026-12-23)

DONE: M1-M8; G1 admin UI (teams, keys and revoke, budgets including token budget, policies, prompts, evals with schema compliance, shadow report, traces); G3 shadow traffic; bonus MCP server, A/B routing, Hindi PII; compatibility gaps closed (unsupported parameters and unusable JSON schemas return 400); structured request log; queue backlog metrics; caps for public eval hooks; demo seed data, [DEMO.md](DEMO.md), k6 script; CI on GitHub with a Docker Compose smoke test (including a refund conversation); review and QA rounds with fixes ([QA-REPORT.md](QA-REPORT.md), [TEST-ROUNDS.md](TEST-ROUNDS.md), [AUDIT.md](AUDIT.md)).
IN PROGRESS: deployment and checks against it.
FAILED: G2 p95 < 50 ms at 50 streams (CI run: 99.7 ms with k6, 119.6 ms with loadtest.py; see README).
BLOCKED / OPEN: see [BLOCKERS.md](BLOCKERS.md).
TESTS: CI run 51329991677 (commit df2c0b0) passed: tests job 305 passed (mock providers), Docker Compose job passed. The earlier run 51326690652 (commit e4e1907, 303 passed) passed too; the load figures quoted are from it. Real Gemini and Groq, locally on 2026-12-23: chat, streaming, tools, JSON schema, fallback both ways, semantic cache and the refund agent passed.
DEPLOYMENT:
<!-- FILL: deployment URLs -->
<!-- FILL: Railway end-to-end results -->
<!-- FILL: Railway load test numbers -->
<!-- FILL: public repository URL -->
NEXT: fill in the deployment results; measure the load target with several gateway workers.
