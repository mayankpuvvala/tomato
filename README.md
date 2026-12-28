# Tomato AI Platform

One OpenAI-compatible gateway between Tomato's product teams and AI providers (Gemini, Groq, OpenAI), with a dashboard and a refund agent built on top of it.

**Live: https://tomato-ai.up.railway.app**

**Video:** [YouTube Link](https://youtu.be/D2dKXloKeJA)

Try the gateway and the refund agent on the front page, then open the dashboard (read-only, no password).

## What it does

- **Routing and fallback:** cheapest, fastest or best-quality model per team, with retries and a circuit breaker.
- **Budgets and rate limits:** reserved atomically before each call and settled into a ledger.
- **Guardrails:** personal data redacted, blocked topics refused, JSON schema enforced.
- **Semantic cache:** a reworded public question is answered without paying again.
- **Prompts and evals:** versioned prompts compared across models before promotion; A/B and shadow traffic.
- **Traces:** cost, latency and every provider attempt per request; MCP tools for spend and errors.
- **Refund agent:** looks up the order, checks the policy, asks for a yes, then creates the refund.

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

```bash
cp .env.example .env      # add provider keys, ADMIN_TOKEN, INTERNAL_API_KEY
docker compose up -d --build
ADMIN_TOKEN=... python scripts/bootstrap.py   # prints AGENT_API_KEY; add it to .env
docker compose up -d refund-agent
```
Gateway :8000, dashboard :8001 (`PUBLIC_DEMO=true` for the front page), agent :8002. Demo data: `ADMIN_TOKEN=... python scripts/seed_demo.py`. Without Docker: `pip install -r requirements-dev.txt`, then `python -m tomato.devstack`.

```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8000/v1", api_key="<team key>")
client.chat.completions.create(model="auto", messages=[{"role": "user", "content": "Explain the refund policy"}])
```

### Serverless hosting

A sleeping host only saves money if a quiet service sends nothing. With `IDLE_SLEEP_S` set, the services close their
Redis and database connections when idle and the workers stop polling (`tomato/idle.py`). Opening the site wakes
everything: workers listen on `WAKE_PORT`, and the control plane calls the addresses in `WAKE_URLS`. Events sent while
a worker sleeps wait in Redis. The first requests after a quiet spell are slower; unset `IDLE_SLEEP_S` to stay warm.

## Performance and tests

| 50 concurrent streams, 500 requests | Gateway overhead p95 |
|---|---|
| Live gateway, real OpenAI calls, after one warm-up round (2 runs, 2026-12-26 to 27) | **11 and 32 ms** |
| Temporary Railway copy, mock provider (2026-12-26) | under 50 ms in 36 of 40 runs |

Every run and setup: [docs/loadtest-railway.md](docs/loadtest-railway.md). `python -m pytest` runs the whole stack against mock providers; [CI](.github/workflows/ci.yml) also builds and smoke-tests the Docker Compose stack.

## Walkthrough questions

**Where does the hot path end?** At the response. Auth, limits, guardrails, cache, routing, the provider call and one ledger insert are inline. Traces and shadow calls leave through Redis streams; a full queue drops events rather than delaying a request. Eval runs are not on the request path at all: they are queued in Postgres and picked up by the eval worker.

**How does the circuit breaker open and close?** Per provider, state in Redis. Five consecutive failures (429, 5xx, timeout, auth; not a 400, 413 or 422, which point at the request) open it, and requests bypass that provider. After 30 s it is half open: one probe is let through; success closes it, failure reopens it. A stream counts as success only when it completes. If every breaker is open, one last-resort call is still tried.

**How is the cache stopped from serving a wrong answer?** In order: (1) only an explicitly public, one-turn question is eligible: no tools, `response_format`, PII, digits, "my order" style or time words, temperature at most 0.3; (2) entries are scoped by team, allowed models, prompt version, routing, model, system text and parameters; (3) if the two questions are identical once framing words are removed, similarity may be up to 0.12 below the team threshold and it is a hit; (4) otherwise similarity must pass the threshold, fixed rules veto visible differences (question word, negation, numbers, direction words, names, a swapped word) and (5) the cheapest model must answer "yes" to "same answer?". No answer, an error or a timeout is a miss. The cost: some honest rewordings miss, and a checked rewording pays one small extra call. Answers containing PII, tool calls or a non-`stop` finish are never stored.

**How is money counted?** An atomic reservation in Redis per provider attempt, settled against actual usage and written to a Postgres ledger. An attempt that times out is billed at its estimate (the provider may have done the work). A stream the client abandons is billed with the provider's usage if it arrived, else an estimate from the text generated. Reservations expire after 300 s.

**What happens if a store is down?** Without the main Redis, limits and budgets cannot be enforced, so requests get `503` (fail closed). A trace queue on its own `TRACE_REDIS_URL` can be lost without stopping requests; events are dropped and counted.

**What breaks first at 10x?** CPU in the Python gateway: limited to 1 vCPU with 16 workers, p95 overhead went past 200 ms. Scale with CPU, `WEB_CONCURRENCY` and replicas; shared state is already in Redis and Postgres. After that, expected and not measured: provider rate limits, Postgres ledger writes, and a trace worker falling behind (watch `tomato_trace_stream_lag`).

## Limitations

- The deployment uses free provider tiers. Groq allows 100 requests a day per key for `openai/gpt-oss-20b`; once used up, ordinary requests fall back to Gemini, calls pinned to that model (evals) fail, and reworded cache questions that need the model check miss.
- Cache favours precision: some rewordings miss. The rewording rules understand English only.
- Blocked topics are keyword based (with synonyms for a few built-in topics) and check user messages and prompt variables only: not system prompts (which may name a topic in order to forbid it), tool results or model output.
- Eval scoring is `contains`, `exact` or `json_schema` (plus the expected text, if a case gives one). No model judges quality.
- Services sleep when idle to save cost. Opening the front page wakes them and shows when each is ready.
- The front page spends from a capped demo team, and its read-only dashboard shows every visitor's requests (PII redacted).
- The refund agent answers only about orders and refunds: a keyword check refuses other messages before any model call. The gateway itself does not judge whether a prompt is on topic; teams restrict it with blocked topics and budgets.
- The demo refund agent has no user authentication (`AGENT_TOKEN` only guards the service). Its sessions, and by default its orders and refunds, are in memory.
- A budget can be overshot by one request if a provider ignores `max_tokens`.
- PII detection is pattern based (spoken digits are caught in English, Hindi, and Hindi written in English letters); names, addresses and UPI ids are not detected.
- Token estimates are used only when a provider sends no usage, or for timed-out attempts (ledger rows are marked `estimated`).
- One rare race during a Redis rebuild can leave a single request's spend out of the live counter; the ledger is still correct.
- Gemini list prices checked 2026-12-23; Groq prices in `tomato/config.py` were not re-verified.

## More

[System design](docs/ARCHITECTURE.md) · [Design choices](docs/DECISIONS.md) · [Demo commands](docs/DEMO.md) · [Interface spec](docs/SPEC.md) · [Reference](docs/REFERENCE.md)
