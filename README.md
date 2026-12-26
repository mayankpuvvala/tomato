# Tomato AI Platform

An OpenAI-compatible gateway between Tomato's product teams and LLM providers: routing and fallback, budgets and rate limits, PII redaction, a semantic cache, a prompt registry with evals, traces and a dashboard, and a refund agent that only talks to models through it.

Demo script (copy-paste commands for the whole story): [docs/DEMO.md](docs/DEMO.md). Interface: [docs/SPEC.md](docs/SPEC.md).
System design diagrams: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Design choices: [docs/DECISIONS.md](docs/DECISIONS.md). Status: [docs/PROGRESS.md](docs/PROGRESS.md), [docs/BLOCKERS.md](docs/BLOCKERS.md).

## Deployment

- Gateway: https://gateway-production-126bebdb.up.railway.app (`POST /v1/chat/completions`, `GET /api/eval/providers`)
- Control API and admin UI: https://control-production-5daa0592.up.railway.app (needs the admin token); MCP at `https://control-production-5daa0592.up.railway.app/mcp`
- Refund agent: https://refund-agent-production.up.railway.app (`POST /chat`, needs its bearer token)
- Tokens are shared privately, never in this repository.
Repository: https://github.com/mayankpuvvala/tomato

Settings: `ENABLE_EVAL_HOOKS=true`, `EVAL_MAX_BUDGET_INR=20`, `EVAL_MAX_RPM=600`, `EVAL_TOTAL_BUDGET_INR=200`, gateway `WEB_CONCURRENCY=16`, `DB_POOL=4`, `DB_POOL_MIN=4`, a limit of 8 vCPU and 8 GB, `REQUEST_LOG=false`; the refund agent has `AGENT_TOKEN` set.

Checked on 2026-12-23 against these URLs with real Gemini and Groq: chat, streaming, tool calls, JSON schema, chaos fallback for both providers (plain and streaming), semantic cache (paraphrase hits, different question and other team miss), blocked topic, per-key RPM 429, budget 429, PII redaction in the reply and the trace, bad key 401, dashboard stats, refund agent creating a refund, an eval of two prompt versions on two models with promotion, `spend_by_team` over MCP, and the admin UI loading (page load only).

One image serves every process: `TOMATO_SERVICE` picks the module (default `tomato.gateway`), and each web service
listens on `PORT` if its own port variable is not set.

## Architecture

```
 client / refund agent
        |  POST /v1/chat/completions
        v
 [gateway] auth -> rate limit -> prompt -> blocked topics -> redact -> budget -> cache -> route
        |                                                                       |
        |  <- response (hot path ends here)            Gemini <-> Groq (retry, breaker, fallback)
        |
        +--> Redis streams (non-blocking) --> [trace worker] --> Postgres traces
                                          --> [eval worker]  --> shadow results
 [control API + admin UI] teams, keys, budgets, policies, prompts, datasets, eval runs, dashboard, /mcp
```

Postgres (with pgvector) holds the control plane, ledger, cache and traces. Redis holds rate limits, budget reservations, breaker state and the queues.

## Run it

Docker:
```bash
cp .env.example .env      # add provider keys, ADMIN_TOKEN, INTERNAL_API_KEY
docker compose up -d --build
ADMIN_TOKEN=... python scripts/bootstrap.py   # prints AGENT_API_KEY; add it to .env
docker compose up -d refund-agent
```
Gateway :8000, control API and UI :8001, agent :8002. Demo teams, a two-version prompt and an eval dataset:
`ADMIN_TOKEN=... python scripts/seed_demo.py` (safe to run again; `--show-keys` creates and prints team keys).

Without Docker (development; temporary Postgres and an in-memory Redis):
```bash
pip install -r requirements-dev.txt
python -m tomato.devstack          # mock providers
python -m tomato.devstack --real   # uses GEMINI_API_KEY and GROQ_API_KEY
```

## Use it

```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8000/v1", api_key="<team key>")
client.chat.completions.create(model="auto", messages=[{"role": "user", "content": "Explain the refund policy"}], stream=True)

# a registered prompt
client.chat.completions.create(model="auto", messages=[],
    extra_body={"prompt": {"name": "refund_reply", "variables": {"order": "..."}}})
```
Headers: `X-Tomato-Route`, `X-Tomato-Cache: off`, `X-Tomato-No-Fallback: true`, `X-Correlation-ID`. Every answered chat response says which provider answered (`x-tomato-provider`), whether it fell back (`x-tomato-fallback`) and whether it came from cache (`x-tomato-cache`).

Test hooks (only with `ENABLE_EVAL_HOOKS=true`): `POST /api/eval/team`, `GET /api/eval/providers`, header `X-Tomato-Chaos: fail-provider=gemini|groq`.

MCP: `python -m tomato.mcp_server` (stdio) or `/mcp` on the control service with the admin token. Try "which team spent the most yesterday?" (`spend_by_team`).

A/B and shadow traffic: `PATCH /admin/teams/{id}` with `{"ab": {"model": "...", "pct": 10}}` or `{"shadow": {...}}`; see `/admin/stats` and `/admin/shadow/report`.

## Compatibility limitations

Only `POST /v1/chat/completions` and `GET /v1/models` (both need a team key) are provided (no embeddings, completions or responses API).

| Input | What happens |
|---|---|
| `functions`, `function_call`, `logprobs`, `top_logprobs`, `logit_bias`, messages with role `function` | `400`, code `unsupported_parameter` (`logprobs: false` is accepted) |
| A JSON schema that cannot be enforced (bad or too many `pattern`s, non-local `$ref` with patterns) | `400`, code `invalid_schema`, before any provider call |
| Fields outside `messages, model, tools, tool_choice, temperature, top_p, stop, n, seed, presence_penalty, frequency_penalty, response_format, parallel_tool_calls, max_tokens, max_completion_tokens, stream, stream_options, prompt` (for example `user`) | accepted and not forwarded |
| `seed`, `presence_penalty`, `frequency_penalty`, `parallel_tool_calls` on a Gemini model | dropped |
| `max_tokens` above `MAX_OUTPUT_TOKENS`; `n` 5 to 8 | lowered to the cap; `n` to 4 (`n` above 8 is `400`) |
| No `max_tokens` and the budget is nearly used | the reservation and the output cap drop to 256, then 128 tokens, before `429 budget_exceeded` |
| `response_format` JSON with `stream: true` | buffered, validated (one repair), then sent as SSE |
| Body over `MAX_BODY_BYTES` | `413` in the OpenAI error shape, code `request_too_large` (control API and agent errors use the same shape) |

`reasoning_effort` is set by the gateway per model (`none` for Gemini, `low` for Groq), and the response's `model` is the
model that answered.

## Behaviour worth knowing

- **Missing metrics.** `fastest` and `best_quality` use a built-in estimate per model (`tomato/config.py`) until a latency or an eval score has been measured; ties break on model name.
- **Budget period.** Team token and INR budgets cover one calendar month, UTC.
- **All providers rate limited** gives `429` with `Retry-After`; any other total failure gives `502`. Budget `429`s carry `x-should-retry: false`.
- **One choice for JSON output.** With a JSON `response_format`, `n` is ignored.

### Trace delivery

Traces are best effort, and billing never depends on them (the ledger is written inline). Once an event is in the Redis stream delivery is at least once: the worker acknowledges only after the insert, and inserts are idempotent. An event can be lost before or around that: a full in-process queue or an unreachable Redis (counted in `tomato_trace_dropped_total`), and, not counted, a gateway crash or a shutdown that cannot flush within 2 s, trimming of the stream beyond 100,000 entries while the worker is down, or an event Postgres cannot store.

## Settings

All from the environment (`.env.example` lists the usual ones; defaults in `tomato/config.py`).

| Variable | Default | What |
|---|---|---|
| `GEMINI_API_KEY`, `GROQ_API_KEY` | - | provider keys; comma separated keys (or `..._KEY2`) are rotated and failed over |
| `ADMIN_TOKEN`, `INTERNAL_API_KEY` | - | super admin token; key the eval/shadow worker uses on the gateway |
| `AGENT_API_KEY`, `AGENT_TOKEN`, `AGENT_MODEL`, `AGENT_DB` | -, -, `auto`, in memory | refund agent: gateway key, token callers must send (set on public deployments), model, SQLite path |
| `DATABASE_URL`, `REDIS_URL`, `TRACE_REDIS_URL` | localhost, localhost, `REDIS_URL` | the last one puts the trace and shadow queues on a separate Redis |
| `ENABLE_EVAL_HOOKS` | `false` | `/api/eval/*`, `X-Tomato-Chaos`, `/metrics` without a token |
| `EVAL_MAX_BUDGET_INR`, `EVAL_MAX_RPM`, `EVAL_TOTAL_BUDGET_INR` | unset (no cap) | caps on keys minted by `/api/eval/team`; the last is one monthly ceiling over all `eval-` teams |
| `CACHE_THRESHOLD`, `CACHE_TTL_S`, `CACHE_VERIFY`, `CACHE_VERIFY_TIMEOUT_S` | 0.92, 3600, `true`, 2.5 | semantic cache; `CACHE_VERIFY` is the second-model check for reworded questions |
| `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_USD_PER_M` | `gemini`, `gemini-embedding-001`, 0.15 | cache embeddings |
| `UPSTREAM_TIMEOUT_S`, `REQUEST_DEADLINE_S`, `MAX_ATTEMPTS_PER_PROVIDER`, `BACKOFF_BASE_S` | 20, 60, 2, 0.2 | timeouts and retries |
| `CB_THRESHOLD`, `CB_COOLDOWN_S` | 5, 30 | circuit breaker |
| `DEFAULT_MAX_TOKENS`, `MAX_OUTPUT_TOKENS`, `MAX_BODY_BYTES` | 1024, 4096, 1000000 | request limits |
| `DEFAULT_RPM`, `DEFAULT_BUDGET_INR`, `RESERVATION_TTL_S`, `USD_INR` | 600, 5000, 300, 85 | limits and pricing |
| `REQUEST_LOG`, `AUTH_CACHE_S` | `true`, 3 | one JSON log line per request (no content); seconds a key and team are cached |
| `HOST`, `PORT`, `GATEWAY_PORT`, `CONTROL_PORT`, `AGENT_PORT`, `WEB_CONCURRENCY`, `DB_POOL`, `REDIS_POOL` | `0.0.0.0`, -, 8000, 8001, 8002, 1, 20, 200 | processes (`WEB_CONCURRENCY` and pools are for the gateway) |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | -, OpenAI URL | optional third provider, on only when the key is set |
| `GATEWAY_URL`, `GEMINI_BASE_URL`, `GROQ_BASE_URL` | localhost, provider URLs | addresses |

## Metrics

`GET /metrics` on the gateway, Prometheus text; needs the admin token unless eval hooks are on:
`tomato_requests_total`, `tomato_errors_total` (status 500 and above), `tomato_fallbacks_total`,
`tomato_cache_hits_total`, `tomato_cache_lookups_total`, `tomato_trace_dropped_total`, `tomato_trace_queue_depth`
(in-process queue), and, from Redis, `tomato_trace_stream_length`, `tomato_trace_stream_lag`,
`tomato_shadow_stream_length`, `tomato_shadow_stream_lag` (what the workers have not finished). Counters are per gateway
process, so with several workers one scrape sees one of them.

## Walkthrough questions

**Where does the hot path end?** At the response. Auth, limits, guardrails, cache, routing, the provider call and one ledger insert are inline. Traces and shadow calls leave through Redis streams; a full queue drops events rather than delaying a request. Eval runs are not on the request path at all: they are queued in Postgres and picked up by the eval worker.

**How does the circuit breaker open and close?** Per provider, state in Redis. Five consecutive failures (429, 5xx, timeout, auth; not a 400, 413 or 422, which point at the request) open it, and requests bypass that provider. After 30 s it is half open: one probe is let through; success closes it, failure reopens it. A stream counts as success only when it completes. If every breaker is open, one last-resort call is still tried.

**How is the cache stopped from serving a wrong answer?** In order: (1) only an explicitly public, one-turn question is eligible: no tools, `response_format`, PII, digits, "my order" style or time words, temperature at most 0.3; (2) entries are scoped by team, allowed models, prompt version, routing, model, system text and parameters; (3) if the two questions are identical once framing words are removed, similarity may be up to 0.12 below the team threshold and it is a hit; (4) otherwise similarity must pass the threshold, fixed rules veto visible differences (question word, negation, numbers, direction words, names, a swapped word) and (5) the cheapest model must answer "yes" to "same answer?". No answer, an error or a timeout is a miss. The cost: some honest rewordings miss, and a checked rewording pays one small extra call. Answers containing PII, tool calls or a non-`stop` finish are never stored.

**How is money counted?** An atomic reservation in Redis per provider attempt, settled against actual usage and written to a Postgres ledger. An attempt that times out is billed at its estimate (the provider may have done the work). A stream the client abandons is billed with the provider's usage if it arrived, else an estimate from the text generated. Reservations expire after 300 s.

**What happens if a store is down?** Without the main Redis, limits and budgets cannot be enforced, so requests get `503` (fail closed). A trace queue on its own `TRACE_REDIS_URL` can be lost without stopping requests; events are dropped and counted.

**What breaks first at 10x?** CPU in the Python gateway: overhead p95 was 7 ms at concurrency 1 on the laptop and grows quickly with concurrency (below). Scale with `WEB_CONCURRENCY` and replicas; shared state is already in Redis and Postgres. After that, expected and not measured: provider rate limits, Postgres ledger writes and pool size, a trace worker falling behind (watch `tomato_trace_stream_lag`), and embedding latency on cache misses.

## Tests

`python -m pytest` runs the whole stack against mock providers. [CI](.github/workflows/ci.yml) runs it, then builds the Docker Compose stack, runs `scripts/compose_smoke.py` (including one refund conversation) and two load tests. CI runs 51326690652 (commit e4e1907, 303 tests passed) and 51329991677 (commit df2c0b0, 305 tests passed) passed both jobs.

`python scripts/real_smoke.py <env-file>` makes a few calls to the real providers. On 2026-12-23, locally, real Gemini and Groq passed chat, streaming, tools, JSON schema, fallback in both directions, the semantic cache and the refund agent.

## Load test

Two tools, both 50 concurrent streams and 500 requests against the mock provider with 100 ms delay:
`python scripts/loadtest.py` and [`scripts/k6.js`](scripts/k6.js) (`k6 run -e GATEWAY_URL=... -e MOCK_URL=... scripts/k6.js`; needs eval hooks on).

**The target (p95 overhead < 50 ms at 50 streams) is met on the live gateway once it is warm:** p95 11 ms in a run of 500 with real OpenAI calls (2026-12-26). The first burst on a cold gateway, CI (one worker) and laptop (one process) runs miss it.

CI run 51326690652, GitHub runner (Linux, 2 logical CPUs, real Postgres and Redis in Compose, one gateway worker, load generator and mock on the same machine):

| Tool | Requests | Errors | Requests/s | Overhead p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|---|---|
| `loadtest.py` | 500 | 0 | 49.1 | 43.9 | 119.6 | 161.9 |
| k6 | 500 | 0 | - | 39.7 | 99.7 | 140.6 |

In the `loadtest.py` run, added time to first byte against calling the mock directly was 211 ms p50 and 844 ms p95.

On Railway on 2026-12-26 (a temporary project with its own Postgres and Redis, 8 logical CPUs, 16 gateway workers, mock provider with 100 ms delay, 50 streams, 500 requests per run), **overhead p95 was under 50 ms in 36 of 40 runs** with 0 errors (two batches: 16 of 20 and 20 of 20, median p95 34 and 28 ms; worst run 75 ms).

On the **live gateway** with real OpenAI calls (`gpt-4o-mini`, 50 streams, 500 requests per run, load sent from a laptop, 2026-12-26):

| Gateway | Warm-up round | Requests OK | Overhead p50 ms | p95 ms |
|---|---|---|---|---|
| limited to 1 vCPU and 1 GB | no | 1,500 of 1,500 (3 runs) | 7 to 9 | 255, 142, 74 |
| limit raised to 8 vCPU and 8 GB | no | 500 of 500 | 7.6 | 73 |
| the same, all database connections opened at start | yes (50 requests, not measured) | 500 of 500 | 4.5 | **11** |

The 1 vCPU limit was the main cause of the misses: a temporary copy with the same limit missed all 8 runs (p95 220 to 343 ms) and passed 6 of 8 without it. What remains is the first burst, when each of the 16 workers looks up the key and opens its connections. Every run: [docs/loadtest-railway.md](docs/loadtest-railway.md).

Earlier run on 2026-12-23 on a Windows laptop (8 logical CPUs, one gateway process, in-memory stand-in for Redis, everything on one machine), taken before later changes to the streaming path:

| Concurrent streams | Requests | Errors | Requests/s | Gateway overhead p50 ms | Gateway overhead p95 ms | Added time to first byte p95 ms |
|---|---|---|---|---|---|---|
| 1 | 100 | 0 | 8.2 | 6.4 | 7.2 | 13.0 |
| 10 | 500 | 0 | 48.5 | 39.8 | 57.3 | 65.1 |
| 50 | 500 | 0 | 56.5 | 233.9 | 399.2 | 557.9 |

*Gateway overhead* is the gateway's own measure (time to response headers minus time waiting on the provider). *Added time to first byte* compares with calling the mock directly at the same concurrency.

The bottleneck in the laptop run was CPU contention in one Python process: throughput stayed near 50-57 requests/s from 10 to 50 streams while latency grew. Several workers were measured later, on Railway (the table above).

## Limitations

- The deployment uses free provider tiers. Groq allows 100 requests a day per key for `openai/gpt-oss-20b`; once used up, ordinary requests fall back to Gemini, calls pinned to that model (evals) fail, and reworded cache questions that need the model check miss.
- Cache favours precision: some rewordings miss. The rewording rules understand English only.
- Blocked topics are keyword based (with synonyms for a few built-in topics) and check user messages and prompt variables only: not system prompts (which may name a topic in order to forbid it), tool results or model output.
- Eval scoring is `contains`, `exact` or `json_schema` (plus the expected text, if a case gives one). No model judges quality.
- The live services use Railway's serverless sleep, so the first request after an idle period can be slow or fail once while a service wakes. Open each `/healthz` first.
- The refund agent answers only about orders and refunds: a keyword check refuses other messages before any model call. The gateway itself does not judge whether a prompt is on topic; teams restrict it with blocked topics and budgets.
- The demo refund agent has no user authentication (`AGENT_TOKEN` only guards the service). Its sessions, and by default its orders and refunds, are in memory.
- A budget can be overshot by one request if a provider ignores `max_tokens`.
- PII detection is pattern based (spoken digits are caught in English, Hindi, and Hindi written in English letters); names, addresses and UPI ids are not detected.
- Token estimates are used only when a provider sends no usage, or for timed-out attempts (ledger rows are marked `estimated`).
- One rare race during a Redis rebuild can leave a single request's spend out of the live counter; the ledger is still correct.
- Gemini list prices checked 2026-12-23; Groq prices in `tomato/config.py` were not re-verified.

## Admin UI

Open `http://localhost:8001/` and sign in with the admin token (or a team admin token). Dark or light, `Ctrl+K` opens a
command palette. No build step and no CDN: third-party JavaScript is vendored in `tomato/web/vendor/`. Change the look in
`tomato/web/theme.css`. Views, sources and licences: [docs/UI.md](docs/UI.md).

![Dashboard](docs/screenshots/02-dashboard.png)
