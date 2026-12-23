"""50 concurrent streams against the gateway with mock providers, so provider time is known and excluded.

    python scripts/loadtest.py                       # starts a local dev stack
    python scripts/loadtest.py --url http://gateway:8000 --mock http://mock:8100   # existing deployment

Overhead is measured two ways: the gateway's own x-tomato-overhead-ms (time to response headers minus time
waiting on the provider), and end to end: time to first byte through the gateway minus time to first byte
calling the mock provider directly at the same concurrency.
"""
import argparse
import asyncio
import json
import os
import platform
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def pct(values, p):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]


async def one(client, url, headers, body):
    start = time.perf_counter()
    async with client.stream("POST", url, json=body, headers=headers) as response:
        first = None
        done = False
        async for line in response.aiter_lines():
            if first is None and line.startswith("data:"):
                first = (time.perf_counter() - start) * 1000
            done |= line == "data: [DONE]"
        overhead = response.headers.get("x-tomato-overhead-ms")
        return (response.status_code == 200 and done, first, (time.perf_counter() - start) * 1000,
                float(overhead) if overhead else None)


async def run(url, headers, concurrency, total):
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(limits=limits, timeout=60) as client:
        gate = asyncio.Semaphore(concurrency)

        async def task(i):
            body = {"model": "openai/gpt-oss-20b", "stream": True,
                    "messages": [{"role": "user", "content": f"load test request number {i} " + "word " * 20}]}
            async with gate:
                try:
                    return await one(client, url, headers, body)
                except httpx.HTTPError:
                    return (False, None, None, None)

        await asyncio.gather(*(task(i) for i in range(concurrency)))  # warm up, not measured
        start = time.perf_counter()
        results = await asyncio.gather(*(task(i) for i in range(total)))
        return results, time.perf_counter() - start


async def measure(gateway, mock, key, args):
    httpx.post(mock + "/__control", json={"provider": "groq", "delay_ms": args.delay_ms}).raise_for_status()
    direct, _ = await run(mock + "/groq/v1/chat/completions", {}, args.concurrency, args.requests)
    through, seconds = await run(gateway + "/v1/chat/completions",
                                 {"Authorization": f"Bearer {key}", "X-Tomato-Cache": "off"},
                                 args.concurrency, args.requests)
    ok = [r for r in through if r[0]]
    base_first = [r[1] for r in direct if r[0]]
    first = [r[1] for r in ok]
    overhead = [r[3] for r in ok if r[3] is not None]
    report = {
        "concurrency": args.concurrency, "requests": args.requests, "provider_delay_ms": args.delay_ms,
        "errors": len(through) - len(ok), "throughput_rps": round(len(ok) / seconds, 1),
        "gateway_reported_overhead_ms": {f"p{p}": round(pct(overhead, p), 1) for p in (50, 95, 99)},
        "ttfb_ms_direct_to_mock": {f"p{p}": round(pct(base_first, p), 1) for p in (50, 95)},
        "ttfb_ms_through_gateway": {f"p{p}": round(pct(first, p), 1) for p in (50, 95)},
        "added_ttfb_ms": {f"p{p}": round(pct(first, p) - pct(base_first, p), 1) for p in (50, 95)},
        "total_ms_through_gateway_p95": round(pct([r[2] for r in ok], 95), 1),
        "mean_total_ms": round(statistics.mean(r[2] for r in ok), 1),
        "host": f"{platform.system()} {platform.machine()}, {os.cpu_count()} logical CPUs, Python {platform.python_version()}",
    }
    print(json.dumps(report, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url")
    parser.add_argument("--mock")
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--requests", type=int, default=500)
    parser.add_argument("--delay-ms", type=int, default=100)
    parser.add_argument("--workers", default="1")
    parser.add_argument("--out")
    args = parser.parse_args()
    if args.url:
        key = httpx.post(args.url + "/api/eval/team", json={"rpm": 100000}).json()["api_key"]
        asyncio.run(measure(args.url, args.mock, key, args))
        return
    from tomato.devstack import DevStack

    with DevStack(env={"WEB_CONCURRENCY": args.workers}) as stack:
        asyncio.run(measure(stack.gateway, stack.mock, stack.new_team(rpm=100000), args))


if __name__ == "__main__":
    main()
