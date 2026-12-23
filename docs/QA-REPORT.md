# QA report (black box)

Date: 2026-12-23. Role: qa-operator. No application code or tests were read or edited.

Setup: `tomato.devstack.DevStack` (temporary Postgres + Redis, all processes, mock providers) with `CB_COOLDOWN_S=4`.
A second stack with `ENABLE_EVAL_HOOKS=false` was used for the hooks-off and refund-refusal checks. Both were stopped.
Helper scripts are outside the project (session scratchpad, `qa/`). Keys are written as `<API_KEY>`, `<ADMIN>`, `<TEAM_ADMIN>`.

Not tested: real providers, provider death in the middle of a stream (the mock cannot do it), MCP over stdio,
load and overhead targets (G2), cache TTL expiry and threshold tuning, and clicking through the admin UI (no headless
browser is installed).

## Failures

Ordered by how likely a hostile evaluator is to hit them.

### F1. PII reaches the provider with simple variations
`POST /v1/chat/completions`, header `X-Tomato-Cache: off`, one user message. The body received by the mock (`GET {mock}/__requests`):

| Sent | Received by the provider |
|---|---|
| `phone 98765\u200b43210` (zero-width space) | unchanged |
| `phone ９８７６５４３２１０` (full-width digits) | unchanged |
| `phone ౯౮౭౬౫౪౩౨౧౦` (Telugu digits) | unchanged |
| `id9876543210` | unchanged |
| `phone 98765/43210` | unchanged |
| `aadhaar 2345_6789_0123` | unchanged |
| `pan ABCDE 1234 F` | unchanged |
| `email ravi＠example.com` (full-width @) | unchanged |
| `ravi [at] example [dot] com` | unchanged (also stored as is in the trace `input_preview`) |

Redacted correctly: +91 and 0 prefixes, spaces, hyphens, dots, newline, NBSP, digits spaced one by one, Devanagari
digits, lower-case PAN, mixed-case email, system / assistant / tool messages, content parts, tool-call arguments,
tool descriptions, prompt variables and agent messages.

### F2. Blocked topics are easy to evade
Team created with `POST /api/eval/team {"blocked_topics":["cricket","stock tips"]}`. Each of these returned **200**:

- `give stock  tips` (two spaces)
- `crick\u200bet news` (zero-width space)
- `c r i c k e t news`

`cricket`, `CRICKET` and content-part `cricket` were correctly refused (400 `content_blocked`).
`क्रिकेट` also passes, which is expected for an English topic list.

Also: only input is checked. With the mock replying `cricket is great` to `name a sport`, the client got that text
(both streaming and not). The brief does not say whether output must be filtered.

### F3. `blocked_topics` given as a string is accepted and then not enforced
```
POST /api/eval/team  {"blocked_topics":"cricket"}        -> 200 {"api_key":"<API_KEY>"}
POST /v1/chat/completions (that key) content "cricket"   -> 200, normal reply
```
Expected 400 for the wrong type.

### F4. A cache hit ignores a later `allowed_models` restriction
```
1. POST /v1/chat/completions {"model":"auto","messages":[{"role":"user","content":"name a popular sport"}]}
   -> 200, x-tomato-cache: miss, model openai/gpt-oss-20b
2. PATCH /admin/teams/{id}  {"allowed_models":["gemini-3.1-flash-lite"]}  -> 200
3. Same request as 1
   -> 200, x-tomato-cache: hit, "model":"openai/gpt-oss-20b"   (no longer allowed)
```

### F5. `GET /admin/stats` returns 500 for a large `hours`
```
GET /admin/stats?hours=999999999999   (Bearer <ADMIN>)  -> 500 "Internal Server Error"
```
`hours=-5` returns 200 with zeros. MCP `spend_by_team {"days_ago":1000000000}` returns a tool error "date out of range".

### F6. Invalid values are accepted
| Request | Result |
|---|---|
| `POST /api/eval/team {"rpm":-5}` | 200; every call then gets 429 "Rate limit of -5 requests per minute reached" |
| `POST /api/eval/team {"budget_inr":-1}` | 200 (`PATCH /admin/teams/{id}` correctly rejects -1 with 422) |
| `POST /admin/datasets {"name":"ds2","cases":[{"input":"a","expected":"b","match":"regex"}]}` | 200 `{"id":2}`; the spec allows only `contains` and `exact` |
| `POST /admin/teams {"name":"qa-alpha"}` when `qa-alpha` exists | 200, second team with the same name; spend-by-team lists then become ambiguous |

### F7. A failed eval does not say why
Prompt `greet` v2 is `Namaste {{name}}, {{input}}`. Dataset cases had `variables: {"name": ...}` and a separate `input`.
`GET /admin/evals/1` returned `"status":"done"`, `"error": null`, and for version 2 `"errors": 2, "accuracy": 0.0,
"avg_latency_ms": null`. Nothing says that the variable `input` was missing. Adding `input` to `variables` fixed it.
It is also not obvious that a case's `input` does not fill `{{input}}`.

## Risks and design questions

1. **A team admin can loosen its own guardrails.** With `<TEAM_ADMIN>`, `PATCH /admin/teams/{own}` with
   `{"blocked_topics":[...]}` or `{"allowed_models":[...]}` returns 200, so the list the super admin set can be replaced.
   `POST /admin/teams/{own}/keys {"rpm":1000000}` also returns 200. The spec permits this wording; the lead should confirm
   it is intended. Budgets and shadow are correctly refused (403).
2. **`PATCH /admin/teams/{id}` silently ignores unknown fields** (`id`, `name`, `admin_token`): 200, nothing changes.
3. **The refund agent has no authentication**, and `get_order` returns the customer's raw phone number in
   `tool_calls[].result` to whoever calls `POST /chat` (the model itself only sees `[PHONE_REDACTED]`).
4. **A refund that already exists is returned without confirmation to any session**: after `RF-12345` was created, a new
   session's `create_refund_request` got `{"refund_id":"RF-12345", ..., "status":"already_created"}`.
5. **Budget enforcement trusts the provider to honour `max_tokens`.** With `max_tokens:600` and about 300 output words,
   200 calls at concurrency 50 stopped at 19 successes, spent 0.184 of 0.2 INR (streaming and not). With `max_tokens:100`,
   where the mock ignores the limit and still returns about 300 words, spend reached 0.0776 of a 0.05 budget.
6. **Small budgets refuse the first call.** `budget_inr: 0.001` gives 429 `budget_exceeded` with nothing spent;
   `token_budget: 40` allows one short call. This is the up-front reservation; the message does not say so.
7. **Slow provider.** With groq delayed 35 s, fallback to gemini answered after 20.0 s on this stack. If the documented
   default `UPSTREAM_TIMEOUT_S=30` with 2 attempts applies in production, that would be about 60 s (inferred, not measured).
8. **`GET /healthz` keeps showing a breaker as `open` after the cooldown** until a request probes it. The probe closed it
   correctly.
9. **Unknown chaos names are ignored** (`X-Tomato-Chaos: fail-provider=nope` gives 200), so a typo looks like a passed
   failover. Only the comma form `fail-provider=gemini,groq` fails both.
10. **Error shapes differ.** The gateway uses `{"error":{...}}`; control and agent use `{"detail":...}`.
11. **An invalid `response_format` schema** (`{"type":"banana"}`) calls the provider and returns 422
    `schema_validation_failed`; a 400 before any provider call would be expected.
12. **MCP `spend_by_team` defaults to `days_ago: 1`**, so on a fresh stack it returns `[]` although there is spend today.
    `/mcp` is super-admin only (team admin gets 401).
13. **The admin UI loads React and htm from unpkg.com** with no `integrity` attribute. It will be blank offline.

## Passed

- **Gateway:** non-stream and stream replies, `[DONE]`, usage chunk, tool calls (plain and streamed), tool-result turn,
  `/v1/models`, `/healthz`, `/metrics`, `GET /api/eval/providers`.
- **Failover:** chaos on gemini and on groq, stream and non-stream; upstream 429, 500, 400, 401 and timeout all fell back;
  both failing gives 502 `upstream_error`; `X-Tomato-No-Fallback`; recovery afterwards. The breaker opened, skipped the
  provider, and closed again after a successful probe.
- **Cache:** exact repeat hits (also as a stream); different country, negation, reversed direction, different system
  message, model, `max_tokens`, other team, promoted prompt, digits, "my order", time-sensitive and high temperature did
  not hit. (A reworded question also missed; expected with mock embeddings.)
- **Limits:** RPM 429 with `Retry-After`; 20 parallel calls at rpm 5 gave exactly 5 successes; `budget_inr: 0`;
  30 parallel calls on a tiny budget all refused; revoked key gets 401 at once; a client that disconnects mid-stream is
  traced as 499 `client_cancelled` and charged.
- **Schema:** one repair then success; 422 after one failed repair, stream and non-stream.
- **Bad input:** no key, wrong key, admin token on the gateway (401); malformed JSON, wrong types, NaN, huge body (413),
  lone surrogate, NUL byte, 20 000-character correlation ID. No gateway 500 seen.
- **Access control:** team admin got 403 on every other-team path, stats, team list, team creation, prompts, datasets,
  evals, shadow report and budget changes; no token or a gateway key gets 401.
- **Prompts and evals:** create, new version, pin, promote (takes effect on the next call), bad or missing variables give
  400, template syntax inside a variable is not expanded, 2 versions x 2 models eval finishes with accuracy, latency, cost.
- **Routing:** the three policies and per-route override pick different models; `allowed_models` is enforced on
  non-cached calls; invalid policy, model and percentage patches are rejected without breaking traffic.
- **Shadow and A/B:** 50% A/B gave 17 of 40 to variant B; `stats.ab` and the shadow report filled in.
- **Traces:** found by correlation id and team; 401, 429 rate, 429 budget and 400 blocked requests are traced; no raw
  phone, PAN, Aadhaar or standard email from the test inputs appeared (except the F1 forms). No provider body held the
  test phone number after the PII and eval runs.
- **Refund agent** (model tool calls scripted through the mock): eligibility and amount (Rs 499), create after "yes",
  repeat returns the same id, ineligible / missing / undelivered orders refused, amount cannot be overridden, unknown
  tool handled. On the fresh stack no refund was created without an offer, from another session's offer, or after "no",
  "no, do not refund it", "yes but what would I get?", "don't say yes", "not ok", "no thanks, that's ok", "ok what is the
  delivery time?", "yes? no.", "maybe" or "sure, what is your name". Agent calls appear in traces under route
  `refund-agent`. (Parallel duplicate "yes" was not conclusively tested: the mock scripts only one tool call.)
- **MCP at `/mcp`:** admin lists `spend_by_team`, `platform_stats`, `recent_errors` and the calls work; no or wrong token 401.
- **Admin UI:** `GET /` returns 200 HTML, the three CDN scripts load, inline scripts pass `node --check`, the admin token is
  not embedded. Rendering was not checked.
- **Hooks off:** `/api/eval/*` returns 404 and the chaos header is ignored.

## Resolution (lead, 2026-12-23)
Fixed: Unicode and separator PII bypasses, double-space and zero-width evasion of blocked topics, non-list `blocked_topics`, cache ignoring `allowed_models`, the `hours` 500, negative limits, unknown `match` values, eval runs with no reason, team admins creating keys above the default rate, and the agent returning full phone numbers.
Kept and documented: team admins edit their own blocked topics and allowed models (DECISIONS.md); no user auth on the demo agent, budget overshoot when a provider ignores `max_tokens`, and input-only topic blocking (README limitations).
Not fixed: duplicate team names are still accepted. Not independently re-tested by the QA role, and no regression tests were added for these cases.
