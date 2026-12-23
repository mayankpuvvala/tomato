# Blockers (resume from here)

| # | Blocked | Why (exact) | To resume |
|---|---------|-------------|-----------|
| 1 | Docker Compose has never been run | no Docker and no WSL distro on the dev PC | do #2 (CI runs it), or run `docker compose up -d --build` on any Docker host, then `python scripts/compose_smoke.py` |
| 2 | CI workflow is not on GitHub | push refused: "refusing to allow an OAuth App to create or update workflow ... without `workflow` scope" | the repo owner runs `gh auth refresh -h github.com -s workflow`, then `mkdir -p .github/workflows && git mv docs/ci.yml.pending .github/workflows/ci.yml && git commit -m "Add CI" && git push` |
| 3 | No public deployment | creates paid resources and needs provider keys on a third party: owner's decision | deploy `docker-compose.yml` services (Postgres with pgvector, Redis, gateway, control, two workers, agent) with `ENABLE_EVAL_HOOKS=false` for any deployment holding real keys (the hooks mint funded keys without auth) |
| 4 | Load target not met | 399 ms p95 at 50 streams on a saturated laptop (README) | measure on Linux with real Redis and `WEB_CONCURRENCY=4` (CI job does the first two) |
| 5 | First Gemini key out of prepaid credit (HTTP 402) | provider billing | top up in AI Studio; the gateway already fails over to the next key |
