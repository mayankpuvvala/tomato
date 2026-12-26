# Load test runs on Railway (2026-12-23)

`scripts/loadtest.py`: 50 concurrent streams, 500 requests, mock provider with 100 ms delay, 8 gateway workers,
8 logical CPUs. Zero errors in every run. Values are gateway overhead p95 in ms, one per run, in order.

| Batch | Code | Request log | Overhead p95 ms | Under 50 ms |
|---|---|---|---|---|
| 1 | 6757cbd/a33c5d4 | on | 709, 85, 216 | 0/3 |
| 2 | a33c5d4 | off | 25, 39, 29, 39 | 4/4 |
| 3 | next commit | off | 231, 110, 141 | 0/3 |
| 4 | next commit | off | 125, 161, 139, 175, 227 | 0/5 |
| 5 (side by side) | a33c5d4 gateway | off | 118, 304, 205, 546 | 0/4 |
| 6 (side by side) | newer gateway | off | 28, 21, 56, 24 | 3/4 |

Batches 5 and 6 show the swings are not caused by the code change between them: the same old code that passed in
batch 2 failed in batch 5. Calling the mock provider directly also varied from 0.3 s to 3.8 s at p95, so the
environment (shared hosts, and load generator and mock competing for CPU) dominates. The most likely explanation is
where a deployment happens to land, which was not proved. Throughput ranged from 25 to 110 requests/s.

## Second round: fixes and a repeatable result (2026-12-23 to 24)

Setup: temporary copies of the gateway, mock provider and load generator on Railway (deleted afterwards), own
database and Redis index, same region and plan as the live services. Mock delay 100 ms with 4 mock workers, 50
concurrent streams, 500 requests per run, 20 runs per batch, `EVAL_TOTAL_BUDGET_INR` set as on the live gateway.

What the diagnostics showed (8 workers, original code):

- The containers were not CPU-throttled (`cpu.max` unlimited, `throttled_usec` 0).
- Idle round trips were 1.4–5.5 ms to Redis and 6–8 ms to Postgres, and a request made 4–6 Redis round trips.
- Each expiry of the 3 s key cache sent waiting requests to Postgres at once: 100–280 ms at p95.
- Workers shared one socket, so client connections piled up: one worker served 226 requests while another served 30.

Changes: one shared key lookup, refreshed before it expires (never served after expiry); rate limit and spend
read in one round trip; breaker check and budget reservation in one round trip; connections opened at start-up;
`hiredis`; one `SO_REUSEPORT` socket per worker; 16 workers with `DB_POOL=4` on 8 logical CPUs.

Gateway overhead p95:

| Code | Workers | Batch | Runs under 50 ms | Median p95 |
|---|---|---|---|---|
| before | 8 | 1 | 4/20 | 72 ms |
| before | 16 | 1 | 3/19 | 70 ms |
| after | 8 | 1 | 6/20 | 66 ms |
| after | 8 | 2 | 11/20 | 48 ms |
| after | 16 | 1 | 18/20 | 10 ms |
| after | 16 | 2 | 20/20 | 11 ms |

Zero errors in the 16-worker batches. The two misses were consecutive runs (359 ms and 185 ms) with identical
code and settings, which points to the shared host. Throughput differed between batches with the speed of the
mock and load generator (about 30 to 145 requests/s); the second 16-worker batch was the busiest (about 130) and
all of it passed. Memory for the 16-worker gateway peaked at 1.33 GB.

## Third round: current code (2026-12-26, commit 17a2605)

**Temporary copy.** Separate Railway project (deleted afterwards) with its own Postgres (pgvector) and Redis, mock provider
(100 ms, 4 workers), gateway with 16 workers and `DB_POOL=4`, 50 streams, 500 requests per run, one load container doing
20 runs back to back. A first attempt was discarded: the copied `EVAL_MAX_RPM=600` rate-limited the load generator.

| Batch | Overhead p95 ms, one per run | Under 50 ms | Errors |
|---|---|---|---|
| 1 | 21, 36, 68, 23, 30, 72, 43, 62, 37, 33, 24, 47, 41, 35, 75, 22, 18, 17, 14, 12 | 16/20 | 0 |
| 2 | 15, 13, 13, 18, 12, 13, 48, 36, 33, 26, 29, 31, 22, 28, 33, 36, 37, 26, 28, 47 | 20/20 | 0 |

**Live gateway.** Real OpenAI calls (`gpt-4o-mini`, `max_tokens` 8, cache off, no fallback), 50 streams, 500 requests per
run, sent from a laptop. Overhead is the gateway's own `x-tomato-overhead-ms`.

| Run | Requests OK | Overhead p50 ms | p95 ms | Requests/s |
|---|---|---|---|---|
| 1 | 500/500 | 7.1 | 254.7 | 42.8 |
| 2 | 500/500 | 7.4 | 142.1 | 41.0 |
| 3 | 500/500 | 8.9 | 73.7 | 43.2 |

## Fourth round: why the live gateway missed (2026-12-26, commit b00171f)

The live gateway had a limit of 1 vCPU and 1 GB for 16 workers (idle memory was already about 920 MB). The limit had
been 8 vCPU until 2026-12-25. The temporary copies used for earlier rounds had no limit, which is why they passed.

**Temporary copy**, mock provider, 8 runs of 500 per setting, after the usual warm-up round:

| vCPU / memory limit | Workers | Overhead p95 ms, one per run | Under 50 ms |
|---|---|---|---|
| 1 / 1 GB | 16 | 276, 283, 343, 344, 316, 220, 290, 257 | 0/8 |
| 1 / 1 GB | 2 | 175, 145, 146, 157, 214, 165, 156, 139 | 0/8 |
| 8 / 8 GB | 16 | 24, 145, 21, 56, 17, 18, 43, 19 | 6/8 |

(One request failed in the first 8 / 8 GB run.)

**Temporary copy, load sent from a laptop**, 8 / 8 GB, 16 workers, 500 requests per run:

| Warm-up | p50 ms | p95 ms | Requests over 50 ms (of which among the first 50) |
|---|---|---|---|
| no | 10, 13, 10 | 933, 52, 56 | 54 (50), 28 (19), 30 (27) |
| yes | 8, 8, 9 | 26, 21, 41 | 7 (1), 1 (1), 16 (0) |

**Live gateway**, real OpenAI: p95 73 ms without warm-up after raising the limit; p95 11.2 ms (p50 4.5, 500 of 500 OK,
40 requests/s) with a warm-up round, after also setting `DB_POOL_MIN=4`. One run each, so the effect of `DB_POOL_MIN`
on its own was not measured.

## Other setups

CI run 51326690652, GitHub runner (Linux, 2 logical CPUs, real Postgres and Redis in Compose, one gateway worker, load generator and mock on the same machine):

| Tool | Requests | Errors | Requests/s | Overhead p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|---|---|
| `loadtest.py` | 500 | 0 | 49.1 | 43.9 | 119.6 | 161.9 |
| k6 | 500 | 0 | - | 39.7 | 99.7 | 140.6 |

In the `loadtest.py` run, added time to first byte against calling the mock directly was 211 ms p50 and 844 ms p95.

Earlier run on 2026-12-23 on a Windows laptop (8 logical CPUs, one gateway process, in-memory stand-in for Redis, everything on one machine), taken before later changes to the streaming path:

| Concurrent streams | Requests | Errors | Requests/s | Gateway overhead p50 ms | Gateway overhead p95 ms | Added time to first byte p95 ms |
|---|---|---|---|---|---|---|
| 1 | 100 | 0 | 8.2 | 6.4 | 7.2 | 13.0 |
| 10 | 500 | 0 | 48.5 | 39.8 | 57.3 | 65.1 |
| 50 | 500 | 0 | 56.5 | 233.9 | 399.2 | 557.9 |

*Gateway overhead* is the gateway's own measure (time to response headers minus time waiting on the provider). *Added time to first byte* compares with calling the mock directly at the same concurrency.

The bottleneck in the laptop run was CPU contention in one Python process: throughput stayed near 50-57 requests/s from 10 to 50 streams while latency grew. Several workers were measured later, on Railway (the table above).

Second warm run after the front page was deployed (2026-12-27): p50 10.1 ms, p95 32.1 ms, 500 of 500 OK, 43 requests/s.
