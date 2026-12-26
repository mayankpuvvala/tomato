# Open items (2026-12-24)

| # | Item | Detail |
|---|------|--------|
| 1 | Load target missed on a cold gateway | Warm, the live gateway meets it (p95 11 ms, one run of 500 with OpenAI). Without a warm-up round the first burst gave p95 73 ms. The earlier 74 to 255 ms came mainly from a 1 vCPU limit, since raised. See [loadtest-railway.md](loadtest-railway.md) |
| 2 | Groq free quota | 100 requests a day and 10 a minute per key for `openai/gpt-oss-20b` (the per-minute limit was hit in a live run on 2026-12-26; requests fell back to Gemini). Once used up, ordinary requests fall back to Gemini and evals pinned to that model fail until it resets |
| 3 | Cache misses some rewordings | 18 of 30 same-answer pairs hit in `scripts/cache_eval.py`, chosen over the risk of wrong answers |

Deployed on Railway: https://gateway-production-126bebdb.up.railway.app and https://control-production-5daa0592.up.railway.app.
