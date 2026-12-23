# Requirements (from the brief)

## Contract
- `POST /v1/chat/completions`, OpenAI compatible, `stream: true` and tools, key in `Authorization: Bearer`.
- `X-Tomato-Chaos: fail-provider=<name>` makes that provider fail for that request only.
- `POST /api/eval/team` `{rpm?, budget_inr?, blocked_topics?}` -> `{"api_key"}`.
- `GET /api/eval/providers` -> `{"providers": [...]}` (the names chaos accepts).
- Unknown model names (e.g. `auto`) route by team policy. Hooks behind an env flag.
- Public GitHub repo created after the brief unlocked.

## Mandatory
| ID | Requirement | Points |
|----|-------------|--------|
| M1 | Streaming + tool calls, 2+ real providers, per-team keys | 15 |
| M2 | cheapest/fastest/best_quality policies; fallback on 429/5xx/timeout; retries, backoff, circuit breaker | 15 |
| M3 | Team token and INR budgets, per-key RPM, clear 429s, usage matches provider counts | 10 |
| M4 | Embedding semantic cache, threshold + TTL, per-team isolation, hit-rate metric | 8 |
| M5 | PII redaction (phone, email, Aadhaar, PAN) before provider and in logs; blocked topics; JSON-schema validation with one repair | 12 |
| M6 | Versioned prompts with variables, eval datasets, v1 vs v2 x 2 models (accuracy, latency, cost), promote without deploy | 12 |
| M7 | Trace per request; dashboard p50/p95, error rate, spend by team; async traces | 10 |
| M8 | Refund agent with tools on mock orders DB through the gateway, traces visible | 8 |
| Eng | Deployment, load test, docs, tests | 10 |

## Good to have
G1 admin UI (teams, keys, budgets, policies). G2 50 concurrent streams, gateway overhead p95 < 50 ms, numbers in README. G3 shadow traffic + comparison report.

## Bonus
MCP server over the platform; A/B routing with online metrics; Hindi PII detection.

## Walkthrough questions
Where the hot path ends; how the breaker opens and closes; how the cache avoids wrong answers; what breaks first at 10x.
