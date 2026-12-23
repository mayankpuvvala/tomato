# Blockers and open items (resume from here)

| # | Item | Why (exact) | To resume |
|---|------|-------------|-----------|
| 1 | Docker Compose cannot run on the dev PC | no Docker and no WSL distro there. It does run in CI (run 51326690652 built and smoke-tested it) | on any Docker host: `docker compose up -d --build`, then `python scripts/compose_smoke.py` (needs `ENABLE_EVAL_HOOKS=true` and `ADMIN_TOKEN`) |
| 2 | Public deployment | see the lines below | deploy the `docker-compose.yml` services (Postgres with pgvector, Redis, gateway, control, two workers, agent). With real keys and eval hooks on, set `EVAL_MAX_BUDGET_INR`, `EVAL_MAX_RPM`, `EVAL_TOTAL_BUDGET_INR` and `AGENT_TOKEN` |
| 3 | Load target not met | p95 overhead at 50 streams: 99.7 ms (k6) and 119.6 ms (loadtest.py) on a 2-CPU CI runner with one worker | measure with more CPUs and `WEB_CONCURRENCY=4` |
| 4 | First Gemini key out of prepaid credit (HTTP 402) | provider billing | top up in AI Studio; the gateway already fails over to the next key |

<!-- FILL: deployment status and URLs -->
