# Design decisions

| Topic | Choice | Why / trade-off |
|-------|--------|-----------------|
| Providers | Gemini + Groq, plus OpenAI when `OPENAI_API_KEY` is set (on for the live gateway), all through OpenAI-compatible APIs | one wire format, so tools and streaming pass through; differences are confined to `shape_body` |
| Keys | several per provider; 401/402/403/404/429 try the next key | found in practice: one key ran out of credit while another worked |
| Fallback point | only before the first chunk; a mid-stream failure sends an error event and no `[DONE]` | splicing two models' answers would be silently wrong |
| Timeouts | a timed-out provider is not retried; the next provider is tried | retrying a hung provider used up the request deadline and nothing else was tried |
| Breaker | per provider, in Redis: 5 consecutive failures open it for 30 s, then one probe. Streams count only when they finish. If every breaker is open, one last-resort try | shared across replicas; a chaos header never touches it |
| Budgets | atomic Lua reservation per attempt (estimate = prompt upper bound + max_tokens), settled with provider usage | 50 concurrent requests cannot spend the same rupee. Reservations expire after 300 s |
| Ledger vs traces | the ledger is written by the gateway (ledger first, then Redis counters); traces are best effort | billing must survive a dropped trace; Redis totals are rebuilt from the ledger after a flush |
| Cache safety | eligibility filter, then scope hash (team, prompt version, policy, route, model, system text, parameters), then cosine threshold, then either the same question once framing words are removed, or fixed difference rules plus a yes from the cheapest model | precision over hit rate: some rephrasings miss. A wrong cached answer is worse than a paid call |
| Cached usage | a hit reports 0 tokens; embedding spend is in INR totals, not in chat token totals | usage matches provider chat token counts |
| PII | regex, applied to every outbound and stored string field; tool arguments are redacted inside the JSON | over-redacts some 10-digit numbers, deliberately |
| Blocked topics | keyword and synonym match on user text and prompt variables | no extra model call on the hot path; paraphrases without the keywords get through |
| Traces | bounded in-process queue (10k) to a Redis stream; worker acks after insert | at-least-once, idempotent on request id. If Redis is down, events are dropped and counted (`tomato_trace_dropped_total`) |
| JSON schema | schema goes into the system prompt plus JSON mode; output is buffered, validated, repaired once | nothing invalid is ever streamed |
| Agent consent | code, not the model, decides: a short plain yes, in the very next turn, to the one order whose amount was just stated | a model can be talked into calling a tool |
| Admin access | `ADMIN_TOKEN` is super admin; each team gets a token that sees only its own team, keys, usage and traces | budgets and shadow traffic are super admin only |

## Team admins manage their own guardrails (QA finding, kept)
A team admin can change its own blocked topics and allowed models: the platform is self-service and these limit only that team's own traffic. Budgets, token budgets and shadow traffic stay super-admin only, and a team cannot create a key above the default requests-per-minute. To make guardrails platform-owned instead, add the two fields to `SUPER_FIELDS` in `tomato/control/app.py`.

## Cancelled streams: billing and tracing
When a client disconnects mid-stream the provider connection is closed and the call is still billed, once, in a task the disconnect cannot cancel. If the provider had already sent a usage block, that usage is charged; otherwise the ledger row is marked `estimated`: prompt tokens from the pre-call estimate (request JSON characters / 3 + 8, deliberately high) and completion tokens as characters received from the provider / 4. The budget reservation is settled to that amount, and the circuit breaker records neither success nor failure. The trace has status 499, error type `client_cancelled` and the redacted partial output; nothing is cached or shadowed. The estimate can differ from the provider's invoice, which may include tokens generated after the last chunk we read. A non-streaming request is not cancelled by a disconnect: the call completes and is billed and traced as usual.

## Migrations and shared schemas
The database is defined by numbered files in `tomato/sql/migrations/`. At start-up, under an advisory lock, each file not yet recorded in `schema_migrations` runs once, in its own transaction. To change the schema, add a file (`002_...sql`); never edit an applied one. `001_baseline.sql` is safe on databases created before versioning, because every statement in it is `IF NOT EXISTS`. There is no down-migration. Shapes shared between services live in `tomato/schemas.py`.
