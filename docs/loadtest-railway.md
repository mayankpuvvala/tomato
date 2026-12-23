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
