# Interface spec (tests are written against this)

## Processes
| Module | Command | Default port |
|--------|---------|--------------|
| gateway | `python -m tomato.gateway` | 8000 (`GATEWAY_PORT`) |
| control API + admin UI | `python -m tomato.control` | 8001 (`CONTROL_PORT`) |
| trace worker | `python -m tomato.workers.trace` | - |
| eval worker (also shadow jobs) | `python -m tomato.workers.evals` | - |
| refund agent | `python -m tomato.agent` | 8002 (`AGENT_PORT`) |
| mock providers (tests only) | `python -m tomato.mockprovider` | 8100 (`MOCK_PORT`) |

Where the port variable is unset, `PORT` is used before the default.

## Test harness
`from tomato.devstack import DevStack`
```python
with DevStack(env={"CB_COOLDOWN_S": "2"}) as s:   # temp Postgres + Redis + all processes, mock providers
    s.gateway, s.control, s.agent, s.mock         # base URLs, no trailing slash
    s.admin_token                                  # Bearer for control /admin/*
    s.new_team(rpm=100, budget_inr=5000, blocked_topics=[])  # -> api_key via /api/eval/team
    s.mock_reset(); s.mock_set(provider="gemini", fail_status=503, fail_times=-1)
    s.mock_requests()                              # [{provider, path, body}] as received by providers
```
Startup takes about 15 s: use one session-scoped stack.

## Mock control
`POST {mock}/__control` `{provider: "gemini"|"groq", fail_status?, fail_times? (-1 = always), delay_ms?, content?, contents? (queue of replies), tool_call? {name, arguments}, die_after_chunks?, verdict? (answer to the cache check)}`; `POST /__reset`; `GET /__requests`.
Default reply text: `mock reply from <provider>: <last user message>`. If the request has tools and the last message is from the user and `tool_call` is set, it returns that tool call. Usage: prompt_tokens/completion_tokens = word counts (min 1).
Mock embeddings: hashed bag of content words (same words => similarity 1.0).

## Gateway
- `POST /v1/chat/completions`. Extra body fields: `prompt: {name, variables, version?}`. Headers: `X-Tomato-Route: <route>`, `X-Tomato-Cache: off`, `X-Tomato-No-Fallback: true`, `X-Correlation-ID`.
- Response headers: `x-request-id`, `x-tomato-provider`, `x-tomato-model`, `x-tomato-cache` (`hit|miss|bypass`), `x-tomato-fallback` (`true|false`), `x-tomato-overhead-ms`.
- Errors: `{"error": {"message", "type", "code"}}`. 401 `invalid_api_key`; 429 `rate_limit_exceeded` (+`Retry-After`); 429 `budget_exceeded`; 400 `content_blocked`; 400 `invalid_request_error` (codes also `unsupported_parameter` for `functions`, `function_call`, `logprobs`, `top_logprobs`, `logit_bias` and `function` messages; `invalid_schema`, also for patterns whose repeats are too large; `model_not_allowed`; `model_not_available` for a pinned model with no provider key); 413 `request_too_large` (body over the size limit; chat ones are traced); 503 `service_unavailable` (Redis down); 500 `internal_error`; 422 `schema_validation_failed`; 502 `upstream_error` when all providers fail.
- Streaming: SSE `data: {chunk}` ... `data: [DONE]`. A `usage` chunk only when `stream_options.include_usage`. If the provider dies after the first chunk: one `data: {"error": ...}` event, no `[DONE]`, no switch of provider.
- Models: `gemini-3.1-flash-lite`, `gemini-3.5-flash-lite` (provider `gemini`), `openai/gpt-oss-20b`, `openai/gpt-oss-120b` (provider `groq`), `gpt-4o-mini` (provider `openai`, only with a key). Anything else, e.g. `auto`, routes by policy.
- PII placeholders: `[PHONE_REDACTED]`, `[EMAIL_REDACTED]`, `[AADHAAR_REDACTED]`, `[PAN_REDACTED]`.
- Cache eligibility: no tools, no `response_format`, one user turn of text (at most 2000 characters) with only system/developer messages besides, temperature <= 0.3 or unset, `n` <= 1, no PII, no digits, nothing personal ("my order", a named person's parcel), not time-sensitive. A reworded candidate above the threshold must pass fixed difference rules and a yes from the cheapest model (`CACHE_VERIFY`); otherwise miss.
- `GET /api/eval/providers`, `POST /api/eval/team` (only with `ENABLE_EVAL_HOOKS=true`, else 404 and chaos ignored).
- `GET /v1/models` (needs a team key), `GET /healthz` (`{ok, breakers}`; 503 if Redis or Postgres is unreachable), `GET /metrics` (admin token required unless eval hooks are on; Prometheus text: `tomato_requests_total`, `tomato_errors_total`, `tomato_fallbacks_total`, `tomato_cache_hits_total`, `tomato_cache_lookups_total`, `tomato_rejected_too_large_total`, `tomato_trace_dropped_total`, `tomato_trace_queue_depth`, `tomato_{trace,shadow}_stream_{length,lag}`).
- Breaker env: `CB_THRESHOLD` (5), `CB_COOLDOWN_S` (30). Retry env: `MAX_ATTEMPTS_PER_PROVIDER` (2), `UPSTREAM_TIMEOUT_S` (20), `REQUEST_DEADLINE_S` (60).
- `/api/eval/team` values are clamped by `EVAL_MAX_BUDGET_INR` and `EVAL_MAX_RPM` when set; `EVAL_TOTAL_BUDGET_INR` caps all `eval-` teams together per month.

## Control API (`Authorization: Bearer <ADMIN_TOKEN>` = super admin)
Control and agent errors use the gateway's shape, `{"error": {"message", "type", "code"}}`, with the same HTTP statuses.
| Method and path | Body / result |
|---|---|
| POST `/admin/teams` | `{name, budget_inr?, token_budget?, routing_policy?, blocked_topics?, cache_threshold?, cache_ttl_s?, cache_enabled?}` -> `{id, ..., admin_token}` (team-scoped admin token) |
| GET `/admin/teams`, GET/PATCH `/admin/teams/{id}` | team fields incl. `routes` `{route: policy}`, `allowed_models`, `shadow` `{model, pct}`, `ab` `{model, pct}` |
| POST `/admin/teams/{id}/keys` | `{rpm?}` -> `{id, api_key}` (shown once) |
| GET `/admin/teams/{id}/keys`, DELETE `/admin/keys/{id}` | list (prefix only) / revoke |
| GET `/admin/teams/{id}/usage` | `{spent_inr, budget_inr, prompt_tokens, completion_tokens, requests}` for this month |
| POST `/admin/prompts` | `{name, messages:[{role, content with {{var}}}]}` creates version 1 (production) |
| POST `/admin/prompts/{name}/versions` | `{messages}` -> `{version}` (not promoted) |
| POST `/admin/prompts/{name}/promote` | `{version}` |
| GET `/admin/prompts`, GET `/admin/prompts/{name}` | versions + `production_version` |
| POST `/admin/datasets`, GET `/admin/datasets` | `{name, cases:[{variables:{}, input, expected, match:"contains"\|"exact"\|"json_schema", schema?}]}` -> `{id}` |
| POST `/admin/evals` | `{dataset_id, prompt_name, versions:[1,2], models:[m1,m2]}` -> `{id, status:"queued"}` |
| GET `/admin/evals/{id}` | `{status: queued\|running\|done\|failed, summary:[{version, model, cases, accuracy, avg_latency_ms, cost_inr, errors, schema_cases, schema_compliance}]}`; GET `/admin/evals` lists the last 50 |
| GET `/admin/traces?team_id=&request_id=&correlation_id=&limit=` | list of traces |
| GET `/admin/stats?hours=24` (1 to 8760) | `{requests, errors, error_rate, p50_ms, p95_ms, cache_hit_rate, fallbacks, spend_by_team:[{team, cost_inr}], provider_failures:{}, ab:[]}` |
| GET `/admin/shadow/report` | comparison of primary vs shadow |
`GET /admin/me` -> `{role, team_id}`. `GET /admin/teams` and `/admin/stats` are super-admin only.
Team admin token: may read and patch only its own team (not budgets or shadow traffic; keys up to the default RPM), manage its own keys, read its own usage and traces. Anything else: 403.
UI: `GET /` on the control service. MCP: `python -m tomato.mcp_server` (stdio) and `/mcp` on control.

## Trace fields
`request_id, correlation_id, team_id, route, policy, provider, model, prompt_name, prompt_version, prompt_tokens, completion_tokens, cost_inr, latency_ms, ttft_ms, overhead_ms, cache_hit, fallback, attempts[{provider, model, status, error, ms}], status, error_type, stream, input_preview, output_preview, created_at, cache, variant, tool_calls[{name, arguments}], tool_results[{name, result}]` (previews and tool steps are redacted).

## Agent
`POST {agent}/chat` `{session_id, message}` -> `{reply, tool_calls:[{name, arguments, result}], correlation_id}`. Tools: `get_order`, `check_refund_eligibility`, `calculate_refund_amount`, `create_refund_request`. A refund is created only after the customer replies with a short plain yes in the message right after the offer; repeating it returns the same refund id. `GET {agent}/orders` lists mock orders: `12345` eligible (delivered 3 days ago, Rs 499), `67890` ineligible (delivered 40 days ago), `24680` not yet delivered, `99999` missing. With `AGENT_TOKEN` set, `/chat` and `/orders` need `Authorization: Bearer <AGENT_TOKEN>`. A session is limited to 20 turns (429).
The agent reads its key from `AGENT_API_KEY` and talks only to `GATEWAY_URL`.
