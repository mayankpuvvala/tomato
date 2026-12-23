# Requirements audit: re-audit (2026-12-23, about 17:50 IST)

> Later the same day: deployed to Railway, every contract checked live with real providers, and the repo made public. The load target stays unreliable (docs/loadtest-railway.md).

Role: independent QA auditor. Only this file was written. Baseline: the original brief and master prompt, not only
`docs/REQUIREMENTS.md`.

**What was audited:** pushed commit `e4e1907` (CI run 51326690652: tests **303 passed**, Compose job passed).
**Snapshot warning:** `tomato/cache.py` (17:44) and `scripts/real_smoke.py` (17:32) changed after that commit and are not
in that CI run.

**Words:** MET = seen working. PARTLY = works with a gap. NOT MET = missing or failing. "Mock" = local stack with mock
providers.

**Real providers and deployment:** real Gemini and Groq checks (chat, stream, tools, schema, fallback both ways, refund
agent) are **reported** by the coordinator as passing locally. This audit did not run them and the repo holds no saved
output. The reported list does not include the semantic cache or an eval run. **Deployment of the latest code is
pending**, so nothing below is verified on a deployment.

## Still not 100%, in order of impact

1. **Deployment** (brief): no URL in the README, docs or repo settings. Hooks on the deployment are unverified. Caps now
   exist (`EVAL_MAX_BUDGET_INR`, `EVAL_MAX_RPM`, `EVAL_TOTAL_BUDGET_INR`; `tests/test_backend_gaps.py:190`), so deploy with
   `ENABLE_EVAL_HOOKS=true` and all three set. `docs/BLOCKERS.md` item 3 still says to turn the hooks off, which would break
   the brief's `/api/eval/*` and chaos contract.
2. **Public repo:** the current code is in `mayankpuvvala/tomato`, which is PRIVATE. The PUBLIC `tomato-ai-platform` was
   last pushed 09:37Z and is old.
3. **G2 load target NOT MET:** CI run 51326690652, 50 streams, 500 requests, no errors: overhead p95 **119.6 ms**
   (`scripts/loadtest.py`) and **99.7 ms** (k6; p50 39.7 ms). Target 50 ms.
4. **Stale docs:** README still shows 399 ms and "not yet measured: Linux", says spelled digits are caught only in Hindi,
   does not mention model confirmation in the cache, and does not link `docs/DEMO.md`. PROGRESS says 146 tests, no CI,
   public repo. BLOCKERS says Compose never ran and CI is not on GitHub.
5. **Semantic cache paraphrases** (M4).
6. **Smaller:** control and agent errors are not OpenAI-shaped; no health checks for the workers; compatibility
   limitations and cancelled-stream billing are not documented; OpenAI is not one of the providers.

## Previous PARTLY / NOT MET items: current status

| Item | Now | Evidence | Still missing |
|------|-----|----------|---------------|
| Public repo | NOT MET | `gh repo view` | publish the current tree |
| Deployment URL, hooks on deployment | NOT MET / pending | none recorded | deploy, verify, record URL |
| Hooks safe with real keys | MET (tests) | `tomato/limits.py:143-182`, `gateway/app.py` `eval_team` | set the three caps at deploy time |
| M4 Semantic cache | **PARTLY** | Hit on mock: "capital of France" / "France's capital"; "how do I" / "how can I reset a password" (one model check). "cancel" vs "start", gold vs silver stay misses; personal questions bypass. `cache.may_match`, `tests/test_backend_gaps.py:78-139` | Still missed on mock: both refund pairs and the delivery-radius pair from the first audit. The radius pair is vetoed by `may_match` itself, so no provider can hit it. The refund pairs pass the veto; they need real embeddings above 0.92. Real-embedding behaviour unverified (the mock verifier is a word-overlap stub) |
| M5 schema with `pattern` | MET | match -> 200 (1 call); mismatch -> 422 after one repair; bad pattern -> 400 with 0 calls | |
| M5 topic "wager", PII extras | MET for the listed types | "wager money on the IPL match" -> 400 | UPI ids and romanised spoken digits pass (not required); keyword topics |
| M6 schema compliance column | MET | `tests/test_control_gaps.py:32-47`, `web/app.js:234` | |
| M6 eval on two real models | PARTLY | mock only | run one on real models and save the result |
| M7 queue backlog | MET | trace worker killed: `tomato_trace_stream_length 42`, `tomato_trace_stream_lag 10` | 413 rejections are still not traced (`bodylimit.py` unchanged) |
| M8 tool steps in traces | unchanged (minor) | agent code unchanged | tool steps appear only inside previews cut at 500 characters |
| G1 revoke, token budget, shadow view | MET (code + API tests) | `web/app.js:135-182, 238-248`; `tests/test_control_gaps.py:73-111` | not clicked through in a browser by this audit |
| G2 load | **NOT MET** | see item 3 | |
| Structured logging | MET | one JSON line per request, no content (`gateway/app.py` `finish`), seen in the gateway log | |
| Health checks | PARTLY | gateway, control, agent `/healthz` 200 | workers none; Compose has no check for control or workers |
| OpenAI-compatible errors | PARTLY | gateway yes | control: `{"detail":"invalid admin token"}`; agent: `{"detail":[...]}` |
| Compatibility limitations | PARTLY | `functions`, `function_call`, `logprobs`, `logit_bias` now 400 `unsupported_parameter` (`check_body`) | not written in README; `user` accepted and dropped |
| Migrations | MET (minimal) | `tomato/sql/schema.sql:91` `ADD COLUMN IF NOT EXISTS`; `tests/test_control_gaps.py:53` | |
| Seed data | MET | `scripts/seed_demo.py` run twice on mock: created, then reset | |
| Cancelled streams defined | PARTLY | code and tests only | one paragraph in DECISIONS |
| Cache only explicitly eligible | PARTLY (minor) | "Where is my food?" and "parcel for Ravi Kumar" now bypass | still a deny list |
| Requests continue when the queue is down | MET when `TRACE_REDIS_URL` is set | `tests/test_backend_gaps.py:229` | default and Compose share one Redis, so an outage is 503 |
| Locust or k6 | MET | `scripts/k6.js` ran in CI, 500/500 | |
| Load report | PARTLY | k6 and loadtest numbers in CI artifacts | CI figures and hardware not in README |
| Compose including refund agent | MET (CI, mock) | "refund agent smoke: OK (mock-driven tool calls)" | mock scripts the tool choice, not a model test |
| README demo commands | PARTLY | `docs/DEMO.md` covers 12 steps | not linked from README; the commands were not executed by this audit |
| Progress reports | PARTLY | format used | content stale |
| Demonstrate agent end to end | PARTLY | mock in CI; real run reported, not saved | save the `real_smoke.py` output in docs |
| Walkthrough Q4 (10x) | PARTLY | unchanged text | "10-17 ms" disagrees with the table (7.2); add Redis, Postgres, trace backlog |
| OpenAI provider (master prompt) | NOT MET | Gemini + Groq | a choice recorded in DECISIONS |
| Suggested repo layout | not followed | suggestion only | |

## Round 2 findings in `docs/TEST-ROUNDS.md`

1. Number lists redacted as Aadhaar: fixed ("wars in 1947 1965 1971" unchanged).
2. PII through correlation id and route: fixed (stored as `[PHONE_REDACTED]`, `[AADHAAR_REDACTED]`).
3. Paraphrase misses: the two examples now hit; see M4.
4. `kill_switch` false block: fixed (200).
5. Redis dying mid-stream: handled, `tests/test_backend_gaps.py:238`.

## Unchanged since the first audit and still MET

M1, M2, M3, M8 (mock); chaos header, `/api/eval/team`, `/api/eval/providers`, unknown-model routing, hooks off by default;
G3 shadow report; MCP (stdio and `/mcp`) and A/B routing locally; Devanagari and Hindi spoken digit redaction. The first
audit's full tables are the version of this file committed in `d3ff4ad0`.

## Targeted test run

`pytest tests/test_backend_gaps.py tests/test_cache.py` on the working tree, including the 17:44 `cache.py` edit:
**75 passed** in 308 s. The full suite was not re-run locally; the 303 passed figure is from CI on `e4e1907`. An earlier
local full run by this audit was cut off when the session ended, after showing at least one failure marker whose test was
never identified.
