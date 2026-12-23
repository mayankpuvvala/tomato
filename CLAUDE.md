# Tomato AI Platform: project rules

Read first, in this order: `docs/REQUIREMENTS.md`, `docs/SPEC.md`, `docs/PROGRESS.md`, `docs/BLOCKERS.md`.

## Rules
1. Implement every item in `docs/REQUIREMENTS.md`. Mandatory M1-M8 first, then G1-G3, then bonus.
2. Work with role-separated agents (`docs/AGENT-ROLES.md`). The author of code never signs off its own review.
3. After each phase update `docs/PROGRESS.md` (DONE / IN PROGRESS / NOT DONE / FAILED / BLOCKED / TESTS / NEXT).
4. Anything blocked goes into `docs/BLOCKERS.md` with the exact error, what was tried and the command to resume.
5. Design choices and their reasons go into `docs/DECISIONS.md`.
6. A feature is done only with test or run evidence. Never invent benchmark numbers.
7. Never commit credentials. `.env` stays local. Keys never appear in logs, traces, docs or test output.
8. Automated tests use the mock providers. Real providers are only for the few calls in `scripts/real_smoke.py`.
9. Test hooks (`/api/eval/*`, `X-Tomato-Chaos`) exist only when `ENABLE_EVAL_HOOKS=true`.
