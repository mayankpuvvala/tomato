# Blockers and open items (resume from here)

| # | Item | Why (exact) | To resume |
|---|------|-------------|-----------|
| 1 | Docker Compose cannot run on the dev PC | no Docker and no WSL distro there. It does run in CI (run 51326690652 built and smoke-tested it) | on any Docker host: `docker compose up -d --build`, then `python scripts/compose_smoke.py` (needs `ENABLE_EVAL_HOOKS=true` and `ADMIN_TOKEN`) |
| 2 | Public deployment | see the lines below | deploy the `docker-compose.yml` services (Postgres with pgvector, Redis, gateway, control, two workers, agent). With real keys and eval hooks on, set `EVAL_MAX_BUDGET_INR`, `EVAL_MAX_RPM`, `EVAL_TOTAL_BUDGET_INR` and `AGENT_TOKEN` |
| 3 | Load target not reliably met | under 50 ms p95 in 7 of 20 Railway runs (8 workers, logging off); 99.7-119.6 ms on a 2-CPU CI runner | dedicated CPUs and a separate load generator; see loadtest-railway.md |
| 4 | First Gemini key out of prepaid credit (HTTP 402) | provider billing | top up in AI Studio; the gateway already fails over to the next key |

Deployed on Railway: https://gateway-production-126bebdb.up.railway.app and https://control-production-5daa0592.up.railway.app.
