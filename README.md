# Tomato AI Platform

An OpenAI-compatible gateway between Tomato's product teams and LLM providers: routing and fallback, budgets and rate limits, PII redaction, a semantic cache, a prompt registry with evals, traces and a dashboard, and a refund agent that only talks to models through it.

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
Gateway :8000, control API and UI :8001, agent :8002.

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
Headers: `X-Tomato-Route`, `X-Tomato-Cache: off`, `X-Tomato-No-Fallback: true`, `X-Correlation-ID`. Every response says which provider answered (`x-tomato-provider`), whether it fell back and whether it came from cache.

Test hooks (only with `ENABLE_EVAL_HOOKS=true`): `POST /api/eval/team`, `GET /api/eval/providers`, header `X-Tomato-Chaos: fail-provider=gemini|groq`.

MCP: `python -m tomato.mcp_server` (stdio) or `/mcp` on the control service with the admin token. Try "which team spent the most yesterday?" (`spend_by_team`).

A/B and shadow traffic: `PATCH /admin/teams/{id}` with `{"ab": {"model": "...", "pct": 10}}` or `{"shadow": {...}}`; see `/admin/stats` and `/admin/shadow/report`.

## Walkthrough questions

**Where does the hot path end?** At the response. Auth, limits, guardrails, cache, routing, the provider call and one ledger insert are inline. Traces, shadow calls and evals leave through Redis streams; a full queue drops events rather than delaying a request.

**How does the circuit breaker open and close?** Per provider, state in Redis. Five consecutive failures (429, 5xx, timeout, auth) open it. After 30 s one request is let through as a probe: success closes it, failure reopens it. A stream counts as success only when it completes.

**How is the cache stopped from serving a wrong answer?** Order: (1) only public one-turn questions are eligible: no tools, schema, PII, digits, "my order" or time words; (2) entries are scoped by team, prompt version, routing, model, system text and parameters; (3) similarity must pass the team threshold; (4) the two questions must be identical once framing words are removed, so "where" never matches "when" and "gold members" never matches "silver members".

**What breaks first at 10x?** CPU in the single Python gateway process: overhead is about 10-17 ms p95 at concurrency 1 but grows quickly with concurrency (see below). Scale with `WEB_CONCURRENCY` and replicas; all shared state is already in Redis and Postgres. After that, expected (not measured): provider rate limits, then Postgres ledger writes, then embedding latency on cache misses.

## Tests

`python -m pytest` runs the whole stack against mock providers. `python scripts/real_smoke.py <env-file>` makes a few real calls.

## Load test

`python scripts/loadtest.py` (50 concurrent streams, 500 requests, mock provider with 100 ms delay).

**The 50-stream target (p95 overhead < 50 ms) is not met on the machine it was measured on.**

Measured 2026-12-23: Windows laptop, 8 logical CPUs, one gateway process, mock provider with 100 ms delay, with the load generator, mock provider, Postgres and a Python in-memory stand-in for Redis all on the same machine. No errors in any run.

| Concurrent streams | Requests | Errors | Requests/s | Gateway overhead p50 ms | Gateway overhead p95 ms | Added time to first byte p95 ms |
|---|---|---|---|---|---|---|
| 1 | 100 | 0 | 8.2 | 6.4 | 7.2 | 13.0 |
| 10 | 500 | 0 | 48.5 | 39.8 | 57.3 | 65.1 |
| 50 | 500 | 0 | 56.5 | 233.9 | 399.2 | 557.9 |

*Gateway overhead* is the gateway's own measure (time to response headers minus time waiting on the provider). *Added time to first byte* compares with calling the mock directly at the same concurrency.

The bottleneck is CPU contention in one Python process: throughput stays near 50-57 requests/s from 10 to 50 streams while latency grows, and a profile shows the time spread over socket I/O, Redis round trips and HTTP client work, with no single hot function. Not yet measured: Linux with real Redis, uvloop and several workers (`WEB_CONCURRENCY`).

## Limitations

- Cache favours precision: a freely reworded question misses.
- Blocked topics are keyword based and check input only, not model output.
- The demo refund agent has no user authentication.
- A budget can be overshot by one request if a provider ignores `max_tokens`.
- PII detection is pattern based (spelled-out digits are caught only in Hindi); names and addresses are not detected.
- Token estimates are used only when a provider sends no usage (rows are marked `estimated`).
- One rare race during a Redis rebuild can leave a single request's spend out of the live counter; the ledger is still correct.
- Gemini list prices checked 2026-12-23; Groq prices in `tomato/config.py` were not re-verified.

## Admin UI

Open `http://localhost:8001/` and sign in with the admin token (or a team admin token). Dark or light, `Ctrl+K` opens a
command palette. No build step and no CDN: third-party JavaScript is vendored in `tomato/web/vendor/`. Change the look in
`tomato/web/theme.css`. Views, sources and licences: [docs/UI.md](docs/UI.md).

![Dashboard](docs/screenshots/02-dashboard.png)
