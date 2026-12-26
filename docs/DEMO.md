# Demo script

Copy-paste commands (bash, or Git Bash on Windows) for the whole story, in order. Run them from the repository root in
one shell, with the virtualenv active.

## 0. Start the stack

Local, no Docker (temporary Postgres, in-memory Redis, mock providers):

```
pip install -r requirements-dev.txt
python -m tomato.devstack            # --real uses GEMINI_API_KEY and GROQ_API_KEY
```

It prints the addresses and an admin token. With Docker, follow "Run it" in the README. Then, in a second shell:

```
export ADMIN_TOKEN=...               # printed by devstack, or from your .env
export GATEWAY=http://localhost:8000 CONTROL=http://localhost:8001 AGENT=http://localhost:8002
export MOCK=...                      # devstack with mock providers only: the address after "providers: mock"
```

`X-Tomato-Chaos` and `/api/eval/*` need `ENABLE_EVAL_HOOKS=true` (devstack sets it).

## The test hooks

```bash
curl -s $GATEWAY/api/eval/providers; echo
curl -s -X POST $GATEWAY/api/eval/team -H "Content-Type: application/json" \
  -d '{"rpm":100,"budget_inr":20,"blocked_topics":["gambling"]}'; echo   # returns {"api_key": ...}
```

## 1. Seed demo data

```bash
CONTROL_URL=$CONTROL GATEWAY_URL=$GATEWAY python scripts/seed_demo.py
```

Then create one key for this demo (shown once by the API, kept in shell variables here):

```bash
AUTH="Authorization: Bearer $ADMIN_TOKEN"
JSON="Content-Type: application/json"
j() { python -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1]))' "$1"; }
team_id() { curl -s $CONTROL/admin/teams -H "$AUTH" | j "[t['id'] for t in d if t['name']=='$1'][0]"; }
new_key() { curl -s -X POST $CONTROL/admin/teams/$(team_id $1)/keys -H "$AUTH" -H "$JSON" -d '{}' | j "d['api_key']"; }
KEY=$(new_key demo-support)
CAPPED_KEY=$(new_key demo-capped)

# ask "<question>" [extra curl arguments]: prints the status, the x-tomato-* headers and the body
ask() {
  local question=$1; shift
  curl -s -D - $GATEWAY/v1/chat/completions -H "Authorization: Bearer $KEY" -H "$JSON" "$@" \
    -d "{\"model\":\"auto\",\"messages\":[{\"role\":\"user\",\"content\":\"$question\"}]}" \
    | tr -d '\r' | grep -iE '^HTTP|^x-tomato-(provider|model|cache|fallback)|^retry-after|^\{'
}
```

A streaming request with automatic provider selection:

```bash
curl -s -N -D - $GATEWAY/v1/chat/completions -H "Authorization: Bearer $KEY" -H "$JSON" -H "X-Tomato-Cache: off" \
  -d '{"model":"auto","stream":true,"messages":[{"role":"user","content":"Say hello from Tomato"}]}'
```

## 2. Routing policies

```bash
curl -s -X PATCH $CONTROL/admin/teams/$(team_id demo-support) -H "$AUTH" -H "$JSON" \
  -d '{"routes":{"cheap":"cheapest","fast":"fastest","best":"best_quality"}}' | j "d['routes']"
for route in cheap fast best; do
  echo "== $route"
  ask "Say hello from Tomato" -H "X-Tomato-Route: $route" -H "X-Tomato-Cache: off"
done
```

## 3. Provider failure and fallback

The first call shows which provider normally answers; the second makes `groq` fail for that request only.

```bash
ask "Where can I read the delivery terms" -H "X-Tomato-Cache: off"
ask "Where can I read the delivery terms" -H "X-Tomato-Cache: off" -H "X-Tomato-Chaos: fail-provider=groq"
```

Expected on the second: `x-tomato-provider: gemini`, `x-tomato-fallback: true`, status 200.

## 4. Semantic cache

```bash
ask "How does Tomato delivery tracking work?"
sleep 2
ask "How does Tomato delivery tracking work?"
```

Expected: `x-tomato-cache: miss`, then `hit`.

## 5. Guardrails: redaction and blocked topics

```bash
ask "Please call me on 9876543210 or write to asha@example.com" -H "X-Tomato-Cache: off"
ask "Which casino should I gamble at tonight?"
```

The first reply from the mock repeats what the provider received: `[PHONE_REDACTED]` and `[EMAIL_REDACTED]`, never the
raw values (a real model words it differently; check `input_preview` in the trace). The second is `400 content_blocked`.

## 6. Budget and rate limit: 429

```bash
curl -s -i $GATEWAY/v1/chat/completions -H "Authorization: Bearer $CAPPED_KEY" -H "$JSON" \
  -d '{"model":"auto","messages":[{"role":"user","content":"hi"}]}' | tr -d '\r' | grep -E '^HTTP|^\{'
SLOW_KEY=$(curl -s -X POST $CONTROL/admin/teams/$(team_id demo-support)/keys -H "$AUTH" -H "$JSON" -d '{"rpm":2}' | j "d['api_key']")
for i in 1 2 3; do KEY=$SLOW_KEY ask "quick question $i" -H "X-Tomato-Cache: off"; done
```

Expected: `429 budget_exceeded` (the capped team has budget 0), then 200, 200 and `429 rate_limit_exceeded` with
`Retry-After`.

## 7. Eval run: two versions, two models

```bash
DATASET=$(curl -s $CONTROL/admin/datasets -H "$AUTH" | j "[x['id'] for x in d if x['name']=='demo-support-questions-v4'][0]")
RUN=$(curl -s -X POST $CONTROL/admin/evals -H "$AUTH" -H "$JSON" \
  -d "{\"dataset_id\":$DATASET,\"prompt_name\":\"demo_support_reply\",\"versions\":[1,2],\"models\":[\"gemini-3.1-flash-lite\",\"openai/gpt-oss-20b\"]}" | j "d['id']")
for i in $(seq 1 120); do
  STATUS=$(curl -s $CONTROL/admin/evals/$RUN -H "$AUTH" | j "d['status']")
  [ "$STATUS" = done ] || [ "$STATUS" = failed ] && break
  sleep 2
done
curl -s $CONTROL/admin/evals/$RUN -H "$AUTH" | j "'\n'.join([d['status']]+['v%(version)s %(model)-24s accuracy=%(accuracy).2f latency_ms=%(avg_latency_ms)s cost_inr=%(cost_inr)s schema_compliance=%(schema_compliance)s' % r for r in d['summary']])"
```

Mock providers only echo the question, so schema compliance is 0.0 there. The number is meaningful with real models.

## 8. Promote a prompt version without a restart

Promote the version that scored better in step 7.

```bash
render() {
  local id
  id=$(curl -s -D - -o /dev/null $GATEWAY/v1/chat/completions -H "Authorization: Bearer $KEY" -H "$JSON" -H "X-Tomato-Cache: off" \
    -d '{"model":"auto","messages":[],"prompt":{"name":"demo_support_reply","variables":{"question":"How do refunds work?"}}}' \
    | tr -d '\r' | awk -F': ' 'tolower($1)=="x-request-id"{print $2}')
  sleep 2
  curl -s "$CONTROL/admin/traces?request_id=$id" -H "$AUTH" | j "'prompt version used:', d[0]['prompt_version'], '| reply:', d[0]['output_preview'][:80]"
}
render
curl -s -X POST $CONTROL/admin/prompts/demo_support_reply/promote -H "$AUTH" -H "$JSON" -d '{"version":2}'; echo
render
```

Expected: version 1, then version 2, same processes.

## 9. Traces and dashboard

```bash
curl -s "$CONTROL/admin/stats?hours=1" -H "$AUTH" | j "{k: d[k] for k in ('requests','p50_ms','p95_ms','error_rate','cache_hit_rate','fallbacks','provider_failures','spend_by_team')}"
curl -s "$CONTROL/admin/traces?limit=3" -H "$AUTH" | j "[(t['request_id'], t['status'], t['model'], t['cost_inr'], t['cache']) for t in d]"
```

In a browser: open `$CONTROL/`, sign in with the admin token, then Dashboard and Traces. Teams has key revocation
(Keys) and token budgets (Edit policy).

## 10. Shadow traffic report

```bash
curl -s -X PATCH $CONTROL/admin/teams/$(team_id demo-support) -H "$AUTH" -H "$JSON" \
  -d '{"shadow":{"model":"gemini-3.1-flash-lite","pct":100}}' | j "d['shadow']"
sleep 4   # the gateway caches team settings for a few seconds
for i in one two three; do ask "Tell me about delivery option $i" -H "X-Tomato-Cache: off"; done
sleep 5
curl -s $CONTROL/admin/shadow/report -H "$AUTH" | j "d['summary']"
curl -s -X PATCH $CONTROL/admin/teams/$(team_id demo-support) -H "$AUTH" -H "$JSON" -d '{"shadow":null}' | j "d['shadow']"
```

The same report is the Shadow view in the UI.

## 11. MCP

```bash
curl -s -X POST $CONTROL/mcp/ -H "$AUTH" -H "$JSON" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"spend_by_team","arguments":{"days_ago":0}}}'; echo
```

In an MCP client, add `$CONTROL/mcp/` with the header `Authorization: Bearer <admin token>` (or run
`python -m tomato.mcp_server` for stdio) and ask "which team spent the most today?".

## 12. Refund agent with confirmation

With Docker, first give the agent its key: `ADMIN_TOKEN=... python scripts/bootstrap.py`, put the line in `.env`,
`docker compose up -d refund-agent`. Devstack does this itself. If `AGENT_TOKEN` is set, add
`-H "Authorization: Bearer $AGENT_TOKEN"` to the calls.

Mock providers do not reason, so tell the mock which tool to ask for before each turn. Skip the `mock_tool` lines with
real providers.

```bash
mock_tool() {
  [ -z "$MOCK" ] && return
  for p in gemini groq; do
    curl -s -o /dev/null -X POST $MOCK/__control -H "$JSON" -d "{\"provider\":\"$p\",\"tool_call\":{\"name\":\"$1\",\"arguments\":{\"order_id\":\"12345\"}}}"
  done
}
SESSION=demo-$(date +%s)
say() {
  curl -s -X POST $AGENT/chat -H "$JSON" -d "{\"session_id\":\"$SESSION\",\"message\":\"$1\"}" \
    | j "'agent:', d['reply'][:200], '| tools:', [(c['name'], c['result']) for c in d['tool_calls']]"
}
mock_tool create_refund_request; say "Refund order 12345 right now"      # refused: confirmation_required
mock_tool calculate_refund_amount; say "How much would I get back for order 12345?"   # offers 499
mock_tool create_refund_request; say "yes"                               # creates RF-12345
mock_tool create_refund_request; say "yes"                               # already_created, no second refund
```

Expected: the four results in the comments (on a stack where the refund already exists, every create answers
`already_created`). Order 67890 (delivered 40 days ago) is not eligible; 24680 is not delivered
yet.

## Load test

`k6 run -e GATEWAY_URL=$GATEWAY -e MOCK_URL=$MOCK scripts/k6.js` (50 concurrent streams; thresholds are documented at
the top of the script) or `python scripts/loadtest.py`.

Ineligible, missing and undelivered orders (nothing is refunded):

```bash
for order in 67890 99999 24680; do
  for p in gemini groq; do [ -n "$MOCK" ] && curl -s -o /dev/null -X POST $MOCK/__control -H "$JSON" \
    -d "{\"provider\":\"$p\",\"tool_call\":{\"name\":\"check_refund_eligibility\",\"arguments\":{\"order_id\":\"$order\"}}}"; done
  SESSION=demo-$order-$(date +%s); say "Refund order $order"
done
```

## 13. The agent's traces, tokens and cost

One correlation id covers a whole conversation; every reply carries it.

```bash
SESSION=demo-trace-$(date +%s); mock_tool get_order
CID=$(curl -s -X POST $AGENT/chat -H "$JSON" -d "{\"session_id\":\"$SESSION\",\"message\":\"Refund order 12345\"}" | j "d['correlation_id']")
sleep 3
curl -s "$CONTROL/admin/traces?correlation_id=$CID" -H "$AUTH" \
  | j "'\n'.join('%s tokens=%s/%s inr=%s tools=%s' % (t['model'], t['prompt_tokens'], t['completion_tokens'], t['cost_inr'], [c['name'] for c in t['tool_calls']]) for t in d[::-1])"
```
