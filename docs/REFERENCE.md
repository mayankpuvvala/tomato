# Reference

Settings, API compatibility, behaviour and metrics. Overview: [README](../README.md).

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
| `GATEWAY_URL`, `AGENT_URL`, `GEMINI_BASE_URL`, `GROQ_BASE_URL` | localhost, localhost, provider URLs | addresses |
| `PUBLIC_DEMO`, `PUBLIC_DEMO_RPM`, `PUBLIC_DEMO_BUDGET_INR` | `false`, 20, 10 | public front page on the control service: try-it panels (one shared per-minute ceiling, a capped team) and a read-only dashboard |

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

## Metrics

`GET /metrics` on the gateway, Prometheus text; needs the admin token unless eval hooks are on:
`tomato_requests_total`, `tomato_errors_total` (status 500 and above), `tomato_fallbacks_total`,
`tomato_cache_hits_total`, `tomato_cache_lookups_total`, `tomato_trace_dropped_total`, `tomato_trace_queue_depth`
(in-process queue), and, from Redis, `tomato_trace_stream_length`, `tomato_trace_stream_lag`,
`tomato_shadow_stream_length`, `tomato_shadow_stream_lag` (what the workers have not finished). Counters are per gateway
process, so with several workers one scrape sees one of them.
