# Requirements audit (2026-12-23)

Role: independent QA auditor. Only this file was written. Compared against the original brief and master prompt
(the owner's first message), not only `docs/REQUIREMENTS.md`.

**Snapshot warning:** code, tests and CI changed while this audit ran (last code edit seen 16:21 IST). The behaviour
probes below were run again after that edit.

Status words: **MET** = seen working. **PARTLY** = works with a gap. **NOT MET** = missing or failing.
"Mock" = local stack with mock providers. No real provider call was made and no deployment was reached.

## Fix first (ordered by what an evaluator will hit)

1. **The public repo is old.** `gh repo view`: `mayankpuvvala/tomato-ai-platform` is PUBLIC (last push 09:37Z, no CI,
   none of the later hardening or UI). The repo with the current work, `mayankpuvvala/tomato` (`origin`), is PRIVATE.
   Close: make `tomato` public, or push the current tree to the public one.
2. **No deployment URL is recorded anywhere** (README, docs). The automated tests need one with the hooks **on**.
   A plan to add real keys with hooks **off** would break the brief's contract (`/api/eval/*`, chaos header). Close: deploy
   with `ENABLE_EVAL_HOOKS=true`, cap what `/api/eval/team` can mint (budget, rpm, a platform-wide ceiling) instead of
   turning it off, and put the URL in the README.
3. **Semantic cache misses most paraphrases** (M4).
4. **Load target not met** (G2).
5. **A valid JSON schema that uses `pattern` always returns 422 after two billed calls** (M5).
6. **README, PROGRESS and BLOCKERS are stale** (test count, CI, Compose, UI, load numbers).

## Brief: core requirements

| ID | Status | Evidence | Missing, and smallest way to close |
|----|--------|----------|------------------------------------|
| M1 Gateway | MET (mock) | openai SDK streamed tool deltas (index, id, split arguments) correct; `auto`, `gpt-4o`, `no-such-model` answer 200; two provider adapters `tomato/config.py:81`; per-team hashed keys `tomato/db.py`; `tests/test_openai_compat.py` | Real-provider behaviour rests on the README/PROGRESS claim (`scripts/real_smoke.py`); no saved output. Close: run it and keep the output in docs |
| M2 Routing, resilience | MET (mock) | cheapest -> `gpt-oss-20b`, fastest -> `gemini-3.1-flash-lite`, best_quality -> `gpt-oss-120b`; per-route override works; chaos on each provider, stream and not, returns 200 from the other; `tests/test_fallback.py`, `test_breaker.py` | none found |
| M3 Budgets, limits | MET | rpm=2: 200, 200, 429 with `Retry-After`; budget 0 -> 429 `budget_exceeded`; 50 concurrent on 0.05 INR: 8 pass, 42 refused; ledger 5/13 tokens = sum of the two responses' usage; `tests/test_limits_usage.py` | README limitation: one request can overshoot if a provider ignores `max_tokens` |
| M4 Semantic cache | PARTLY | Exact repeat and "How does the X policy at Tomato work?" hit; TTL, team and prompt isolation in `tests/test_cache.py`. **Missed:** "How do refunds work at Tomato?" / "How does the Tomato refund process work?"; "delivery radius" / "How far does Tomato deliver?"; "Can I get a refund for a cancelled meal?" / "Is a refund possible for..." | `cache.py` `same_question` requires near-identical words, so the embedding and threshold add almost nothing and lowering the threshold cannot add hits. Close: above the threshold, accept rewordings while still rejecting differences in entities, numbers, negation, question word and direction; measure with real embeddings |
| M5 Guardrails | PARTLY | Phone, email, Aadhaar (including 1234...), PAN, Devanagari digits redacted before the mock provider; 0 raw values in traces, cache, eval, shadow tables and process logs; `gambling`, `casino` -> 400; bad JSON repaired once, else 422, also when `stream:true` | (a) schema containing `pattern`/`patternProperties` is refused only after calling the model twice (`guardrails.validate_json`). Close: support patterns with a time-limited regex, or return 400 before any provider call. (b) Topics are keyword lists: "Help me wager money on the IPL match" -> 200; add synonyms or document. (c) UPI ids and romanised spoken digits pass (not in the required list) |
| M6 Prompts, evals | PARTLY | Version, variables, promote without restart (`tests/test_prompts_evals.py`); run of 2 versions x 2 models finished with accuracy, latency, cost | No schema-compliance column although the master prompt asks for it; no evidence of a run on real models; no seeded dataset or prompts for the demo |
| M7 Observability | PARTLY | Traces carry route, provider, tokens, INR, latency, cache, attempts; dashboard p50/p95, error rate, spend by team (screenshot `docs/screenshots/02-dashboard.png`); trace worker killed: 10/10 requests 200 in 0.42 s | **Queue backlog is not exposed:** with the worker dead the Redis stream held 162 events while `tomato_trace_queue_depth` read 0 (it measures only the in-process queue). Close: add `XLEN` / consumer-group lag to `/metrics`. Requests rejected by the body-size middleware are not traced |
| M8 Refund agent | MET (mock) | offer Rs 499 -> "yes" -> `RF-12345`; traces under route `refund-agent` with a correlation id; `tests/test_agent.py` (ineligible, missing, no-offer, declined, idempotent) | Tool steps appear only inside previews cut at 500 characters, not as their own entries. Real-model run not re-verified |

## Brief: contract and test hooks

| Item | Status | Evidence / gap |
|------|--------|----------------|
| `/v1/chat/completions`, Bearer, stream, tools | MET (mock) | M1 |
| `X-Tomato-Chaos: fail-provider=<name>` | MET | falls back per request; breakers stay closed. Unknown names such as `openai` are silently ignored (200) |
| `POST /api/eval/team`, `GET /api/eval/providers` | MET | `{"api_key"}`; `{"providers":["gemini","groq"]}`; huge `rpm` now 400 |
| Unknown model routes by policy | MET | three unknown names |
| Hooks behind env flag, off by default | MET | `tests/test_eval_hooks_off.py` |
| Hooks enabled **on your deployment** | NOT MET / unverified | no URL |
| Public GitHub repo | NOT MET for current code | see Fix first 1. "Created after the brief unlocked" cannot be checked: unlock time unknown |

## Architecture and stack

| Item | Status | Note |
|------|--------|------|
| Gateway, control plane + UI, async trace pipeline, eval runner, reference agent, separately runnable | MET | separate modules and processes |
| Postgres, Redis, pgvector, Redis Streams | MET (in CI) | local dev uses fakeredis |
| At least 2 real LLM providers | MET (claimed) | Gemini + Groq |
| Master prompt: **OpenAI** and Gemini | NOT MET | Groq was used; recorded in DECISIONS. An adapter for OpenAI is one `Provider` row plus models, and needs a key |

## Good to have and bonus

| Item | Status | Evidence / gap |
|------|--------|----------------|
| G1 Admin UI (teams, keys, budgets, policies) | PARTLY | create team, budget, new key, usage, edit-policy JSON; screenshots exist. The super admin cannot revoke a key in the UI (only the team view has Revoke); token budget has no field; no shadow report view. Close: add the revoke button to the Teams view |
| G2 50 streams, overhead p95 < 50 ms, numbers in README | **NOT MET** | README: 399 ms (laptop). CI run 51313121761 (Linux, 2 CPUs, real Redis and Postgres): p50 47.7, **p95 112.9 ms**, 45.7 req/s, 0 errors; not in the README. Not re-run here, to avoid disturbing concurrent performance work. Close: more workers/CPUs, re-measure, publish the figure even if it misses |
| G3 Shadow traffic + report | MET (mock) | `/admin/shadow/report`: 3 samples, similarity, latency, cost. Similarity is word overlap |
| MCP server | MET locally | stdio and `/mcp`: tools listed, `spend_by_team` returned rows. "Working live" (bonus points) needs the deployment |
| A/B routing with online metrics | MET locally | 50% split: 14/16; per-variant latency, cost, errors |
| Hindi PII | MET (narrow) | Devanagari digits and Hindi spoken digits; no names or addresses, no romanised Hindi |

## Walkthrough questions (README)

| Question | Status | Note |
|----------|--------|------|
| Where the hot path ends | MET | Also say that the ledger write is inside it |
| How the breaker opens and closes | MET | matches `tomato/limits.py`; add "open = bypass, half-open = one probe" wording |
| How the cache avoids wrong answers | MET | also state the cost: low paraphrase hit rate |
| What breaks first at 10x | PARTLY | "10-17 ms p95 at concurrency 1" disagrees with the table (7.2); CI numbers missing; only the gateway has a scaling plan. Add one line each for Redis, Postgres pool/ledger, trace backlog, embeddings, provider limits |

## Master prompt, line by line

| Line | Status | Note |
|------|--------|------|
| Deployable repo; run tests; demonstrate the agent end to end | PARTLY | tests and agent flow pass on mock; no recorded real end-to-end demo |
| No scaffolding or mocked success responses | MET | mocks are test-only |
| Python/FastAPI, Postgres+pgvector, Redis, Streams, Compose, React | MET | React vendored, no build step |
| Credentials from env; doubles separate from real tests | MET | |
| Shared schemas, migrations | PARTLY | one idempotent `schema.sql`; it cannot alter an existing table |
| Structured logging | NOT MET | access logs off, level warning, no structured request log. Close: one JSON log line per request (ids, status, latency; no content) |
| Health checks | PARTLY | gateway, control, agent have `/healthz`; workers none; Compose checks only postgres, redis, gateway |
| OpenAI-compatible errors | PARTLY | gateway yes; control and agent return `{"detail":...}` |
| Normalise provider differences; **document compatibility limitations** | NOT MET (documentation) | legacy `functions`, `function_call`, `logprobs`, `user` are accepted with 200 and dropped. Close: a README section, or 400 |
| Explicit known models respect team restrictions | MET | `model_not_allowed` |
| Retries with backoff and jitter, deadline, Retry-After | MET | `gateway/app.py` `call_with_fallback` |
| Breaker states configurable, shared across replicas | MET | state in Redis |
| No fallback after first output; record attempts and reasons | MET | `test_no_provider_switch_after_first_chunk` |
| Atomic reservations including retries and repair; reconcile; durable ledger | MET | |
| Define cancelled streams, missing usage, reservation expiry | PARTLY | expiry and missing usage written down; cancelled-stream billing is in code and tests, not in docs |
| Cache: only **explicitly** eligible, non-personalised requests | PARTLY | eligibility is a deny list: "Where is my food?" and "Where is the parcel for Ravi Kumar?" were cached and hit (within one team). Close: opt-in per route/team, or widen the personal patterns |
| Cache tests: paraphrase, cross-team, prompt version, expiry, different orders | MET | |
| Redaction tested in messages, arguments, results, errors, traces; no keys in logs | MET | |
| Blocked topics before provider; schema buffered and repaired once | MET | gaps under M5 |
| Immutable versions, production pointer; persisted eval configuration | MET | run stores a snapshot |
| Eval: accuracy, latency, cost, **schema compliance**, two **real** models | PARTLY | see M6 |
| Eval results and promotion in UI | MET | code and screenshots |
| Bounded non-blocking publisher; dropped metric | MET | `tracing.py` |
| Expose queue **backlog** | NOT MET | see M7 |
| Document delivery guarantees | MET | DECISIONS "Traces" |
| Queue unavailable: requests continue | NOT MET | Redis down -> 503 for every request (queue shares Redis with limits). Failing closed for budgets is defensible; say so, or give the publisher its own `TRACE_REDIS_URL` |
| Dashboard fields | MET | |
| Agent: four tools, mock DB, gateway only, confirmation, idempotent, three cases | MET | |
| Control plane features; hashed keys; separate admin auth | MET | |
| Load test with **Locust or k6** | NOT MET | custom `scripts/loadtest.py`. Close: add a k6 or Locust script |
| Report methodology, hardware, mode, throughput, errors, bottleneck | PARTLY | present for the laptop run; provider time to first token and concurrent connections are not reported separately; CI run not reported |
| Never invent numbers; report a miss | MET | |
| Working Docker Compose deployment | MET (CI, mock) | run 51313121761 built and smoke-tested it. `refund-agent` is not started in CI and was never run under Compose |
| Migrations and **seed data** | PARTLY | mock orders only; no seeded team, prompt or dataset. Close: a `scripts/seed_demo.py` |
| `.env.example`; unit, integration, chaos, concurrency tests | MET | |
| README: setup, API examples, architecture, limitations, **demo commands** | PARTLY | no demo script for the 12-step story (brief section 18). Close: add `docs/DEMO.md` with the commands |
| Public repo after unlock | NOT MET for current code | Fix first 1 |
| Progress reports in DONE/.../NEXT form | PARTLY | format used; content stale |
| Independent review of streaming, budgets, cache | MET | `docs/QA-REPORT.md`, `docs/TEST-ROUNDS.md` |
| Suggested repo layout (`services/`, `migrations/`, `Makefile`) | not followed | a suggestion, not a requirement |

## Smaller open items seen in `docs/TEST-ROUNDS.md`

That round was run before the 16:21 edits. Re-checked here and now fixed: "glass of wine"/"wine glass" false hit,
1234 Aadhaar, small-budget first call, provider headers on cache hits, huge `rpm`, Redis-down 500 (now 503),
`stock-tips`, `c.r.i.c.k.e.t` / `cr1cket`, mangled agent correlation ids (0 of 100,000), English spoken digits.
Not re-checked: out-of-range values on the control API (its item 4), the two cache hit-rate definitions (item 9) and
the long "Spend by team" card (item 10).

## Test runs

- Suite before the 16:21 edits: **210 passed** in 423 s.
- Suite after them (started about 16:27): **210 passed** in 416 s. `tests/test_round1.py` (written 16:31) is not in that count and was not run.

## Added while this audit was being written

- `scripts/seed_demo.py` (16:36): run twice on a mock stack, exit 0 both times, creates 3 teams, a 2-version prompt and
  a dataset. This closes the seed-data gap (M6, "Migrations and seed data") once committed and listed in the README.
- `scripts/k6.js` (16:36): answers the "Locust or k6" line. **Not run** (k6 is not installed here), so that line stays
  unverified. No `docs/DEMO.md` yet.
