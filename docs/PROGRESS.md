# Progress (2026-12-25)

DONE: M1-M8; G1 admin UI (teams, keys and revoke, budgets including token budget, policies, prompts, evals with per-case results and schema compliance, shadow report, traces with tool steps); G3 shadow traffic; bonus MCP server, A/B routing, Hindi PII; deployment on Railway; public repository; fixes from a three-part audit against the brief (see below).

IN PROGRESS: nothing.

NOT DONE: nothing required by the brief. Not provided: OpenAI as a live provider (supported; needs a key), versioned database migrations (see [DECISIONS.md](DECISIONS.md)).

FAILED: G2 (p95 < 50 ms at 50 streams) is missed on CI and laptop runs. It was met in 38 of 40 runs on temporary Railway copies with a mock provider and was not measured on the live gateway ([loadtest-railway.md](loadtest-railway.md)).

BLOCKED: see [BLOCKERS.md](BLOCKERS.md).

TESTS: CI runs the full suite and the Docker Compose stack on every push.

NEXT: load test on the live gateway with a paid provider tier; metrics aggregated across gateway workers; alerts on queue lag and breaker state.

## Audit fixes, 2026-12-25
- Chaos requests could fail while another model of the other provider was healthy (a per-model quota opened the provider breaker).
- "New version" in the UI merged all prompt messages into one system message.
- Some transactional questions were cacheable; cache scope ignored the penalty settings.
- `finish_reason` now says `tool_calls` whenever tools are called; a role-only first chunk no longer blocks fallback.
- Every provider rate limited is now 429 with `Retry-After`; JSON output is limited to one choice.
- Cache-hit traces name the model; tool calls and results are traced; one correlation id per refund conversation.
- More spoken Hindi digits and "double/triple" forms are redacted; natural confirmations are accepted by the agent.
- Structured logs in every service; eval cases and snapshot readable; dashboard charts follow the time window.
