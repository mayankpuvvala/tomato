# Load test runs on Railway (2026-12-23)

`scripts/loadtest.py`: 50 concurrent streams, 500 requests, mock provider with 100 ms delay, 8 gateway workers,
8 logical CPUs. Zero errors in every run. Values are gateway overhead p95 in ms, one per run, in order.

| Batch | Code | Request log | Overhead p95 ms | Under 50 ms |
|---|---|---|---|---|
| 1 | e4e1907/df2c0b0 | on | 709, 85, 216 | 0/3 |
| 2 | df2c0b0 | off | 25, 39, 29, 39 | 4/4 |
| 3 | next commit | off | 231, 110, 141 | 0/3 |
| 4 | next commit | off | 125, 161, 139, 175, 227 | 0/5 |
| 5 (side by side) | df2c0b0 gateway | off | 118, 304, 205, 546 | 0/4 |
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
