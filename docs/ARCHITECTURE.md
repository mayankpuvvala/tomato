# System design: where every request goes

Read top to bottom. Each diagram zooms into one part of the first. File names say where the code is.

## 1. The whole system

```
+--------------------+     +--------------------+     +--------------------+
| Product team apps  |     | Refund agent :8002 |     | Admin (browser) or |
| any OpenAI SDK     |     | tomato/agent       |     | AI assistant (MCP) |
+---------+----------+     +---------+----------+     +---------+----------+
          |  team API key            |  its own team key        |  admin token
          +-------------+------------+                          |
                        v                                       v
        +-------------------------------+       +-------------------------------+
        | GATEWAY :8000   (data plane)  |       | CONTROL PLANE :8001           |
        | tomato/gateway                |       | tomato/control + tomato/web   |
        | on the request path           |       | teams, keys, budgets, prompts |
        +--+----------+-------------+---+       | evals, stats, UI, /mcp        |
           |          |             |           +---------------+---------------+
           |          |             |                           |
           |          |             v                           |
           |          |    +----------------+                   |
           |          |    | LLM PROVIDERS  |                   |
           |          |    | Gemini   Groq  |                   |
           |          |    +----------------+                   |
           v          v                                         v
  +----------------+  +-------------------------------------------------------+
  | REDIS          |  | POSTGRES + pgvector                                   |
  | rate limits    |  | teams, api_keys, usage_ledger, prompts, datasets,     |
  | budget holds   |  | eval_runs, traces, shadow_results, semantic_cache     |
  | breaker state  |  +-------------------------------------------------------+
  | latency        |              ^                          ^
  | streams:       |              |                          |
  |  traces, shadow|      +-------+--------+        +--------+---------+
  +-------+--------+      | TRACE WORKER   |        | EVAL WORKER      |
          |               | workers/trace  |        | workers/evals    |
          +-------------->+----------------+        +--------+---------+
          |   "traces" stream                                |
          +----------- "shadow" stream --------------------->+
                                                             |
                           model calls go back through the GATEWAY
```

## 2. One request through the gateway (the hot path)

Code: `handle()` in `tomato/gateway/app.py`.

```
 POST /v1/chat/completions   Authorization: Bearer <team key>
   |
   v
 [ 1. Who are you?      ] --- unknown or revoked key ------> 401
   |                        (key hashed; cached 3 s)
   v
 [ 2. Too fast?         ] --- over requests per minute ----> 429 + Retry-After
   |                        (sliding 60 s window in Redis)
   v
 [ 3. Valid request?    ] --- bad field or bad schema -----> 400
   |
   v
 [ 4. Saved prompt?     ]     fill {{variables}} from the registry
   |
   v
 [ 5. Guardrails        ] --- blocked topic ---------------> 400 content_blocked
   |                          phone, email, Aadhaar, PAN -> [..._REDACTED]
   v
 [ 6. Money left?       ] --- budget used up --------------> 429 budget_exceeded
   |
   v
 [ 7. Semantic cache    ] --- safe match ------------------> answer now (0 tokens)
   |  miss or not eligible                                       |
   v                                                             |
 [ 8. Pick models       ]     policy: cheapest / fastest / best  |
   |                                                             |
   v                                                             |
 [ 9. Call a provider   ] --- all fail --------------------> 502 |
   |  (diagram 3 and 4)                                          |
   v                                                             |
 [10. Bill actual usage ]     Postgres ledger, settle in Redis   |
   |                                                             |
   v                                                             |
 [11. Respond (stream or JSON) ]  <------------------------------+
   |
   v                 ===== HOT PATH ENDS HERE =====
 [12. Put trace and shadow job on a queue; do not wait ]
```

## 3. Fallback, retries and the circuit breaker

Code: `call_with_fallback()` in `tomato/gateway/app.py`, `_ALLOW` / `_RECORD` in `tomato/limits.py`.

```
 candidates, best first:  [ provider A model ]  [ provider B model ]  [ ...others ]
                                   |
                                   v
            +-- chaos header names A? ---- yes ----> skip (breaker untouched)
            |
            +-- A's breaker open? -------- yes ----> skip
            |
            v
        hold money (diagram 4)  -->  call A  --- first chunk / answer ---> use it
                                        |
                              429, 5xx, timeout
                                        |
                  429/5xx: wait (backoff + jitter or Retry-After), try A once more
                  timeout: do not retry A
                                        |
                                        v
                               try provider B the same way

 After the FIRST CHUNK reaches the client there is no switching: an error event is sent.
```

```
 CIRCUIT BREAKER (one per provider, stored in Redis, shared by all gateway copies)

     +----------+   5 failures in a row   +----------+
     |  CLOSED  | ----------------------> |   OPEN   |
     |  normal  |                         | skip it  |
     +----------+                         +----+-----+
          ^                                    |  after 30 s
          |                                    v
          |        probe succeeds         +----------+
          +-------------------------------| HALF OPEN|
                                          | 1 probe  |---- probe fails ----> OPEN
                                          +----------+
```

## 4. Budgets: reserve, call, settle

Code: `tomato/limits.py`. This is why 50 parallel requests cannot spend the same rupee.

```
 before the call                 after the call
 +---------------------------+   +------------------------------+
 | Lua script in Redis:      |   | write real cost to           |
 | spent + held + worst case |   | usage_ledger (Postgres)      |
 |        <= budget ?        |   | release the hold,            |
 |  yes: hold it             |   | add the real cost            |
 |  no : 429                 |   +------------------------------+
 +---------------------------+
   one indivisible step          hold expires after 300 s if a process dies
                                 Redis wiped? totals are rebuilt from the ledger
```

## 5. Semantic cache: is it safe to reuse?

Code: `tomato/cache.py`.

```
 question
   |
   v
 eligible?  no tools, no JSON format, one user turn, temperature <= 0.3,
   |        no PII, no digits, not "my order", not "today"       --- no ---> call provider
   v
 same scope? team + prompt version + policy + route + model
   |         + system text + settings, not expired               --- no ---> call provider
   v
 same words once framing is removed, and close enough?  -------- yes ------> CACHE HIT
   | no
   v
 similarity >= team threshold?  --------------------------------- no ------> call provider
   |
   v
 word rules: negation, numbers, direction, names, swapped word   - differ -> call provider
   |
   v
 cheapest model asked "same answer?"  --- yes ---> CACHE HIT
                                      --- no, error or timeout --> call provider
```

## 6. JSON-schema answers

```
 request with a schema --> model answers --> buffer (never streamed yet)
                                                  |
                                             valid JSON? -- yes --> send to client
                                                  | no
                                                  v
                                     ask ONCE to repair --> valid? -- yes --> send
                                                                    -- no ---> 422
```

## 7. What happens after the response (never blocks the caller)

```
 gateway --> in-memory queue (10,000) --> Redis stream "traces" --> trace worker --> traces table
                    |                                                  |
                    | full or Redis down: drop and count               | ack only after insert;
                    v                                                  | unacked events are
          tomato_trace_dropped_total                                   | picked up again

 gateway --> Redis stream "shadow" --> eval worker --> same question to candidate model
                                                   --> shadow_results --> comparison report
```

## 8. Prompts and evals

```
 admin creates prompt v1, v2  -->  prompts + prompt_versions (a pointer says which is live)
                                          |
 admin starts an eval:  dataset x {v1, v2} x {model A, model B}
                                          |
                                          v
                   queued in Postgres (eval_runs), not in Redis
                                          |
                                          v
                   eval worker --> gateway --> providers
                          |
                          v
      accuracy, latency, cost, schema compliance per (version, model)
                          |
                          +--> model_scores (feeds the "best_quality" policy)
 admin clicks Promote --> live pointer moves --> next request uses it, no deploy
```

## 9. Refund agent

Code: `tomato/agent`. It has no provider key; it can only reach the gateway.

```
 customer --> agent --> gateway --> model: "call get_order"
                |                         |
                |<------------------------+
                v
          get_order -> check_refund_eligibility -> calculate_refund_amount
                |                                        |
                |                               "Rs 499, shall I proceed?"
                v
          customer says "yes" (next message, short and plain)
                |
                v
          create_refund_request      <-- refused by CODE without that yes
                                         same order twice: same refund id

 every model call of one conversation shares one correlation id --> visible in Traces
```

## 10. Where it runs (Railway)

```
 internet
   |
   +--> gateway        (16 worker processes)  ---+
   +--> control        (API, UI, /mcp)        ---+--> Redis   (managed)
   +--> refund-agent                          ---+--> Postgres (managed, pgvector)
        trace-worker   (no public address)    ---+
        eval-worker    (no public address)    ---+

 one Docker image for all five; TOMATO_SERVICE picks which program starts
 locally: docker compose up  (or  python -m tomato.devstack  without Docker)
```
