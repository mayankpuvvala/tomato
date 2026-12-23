"""Measures the semantic cache decision on the labelled pairs in tests/data/cache_pairs.json with real providers.
A pair is (question already cached, question asked). Embeddings and model verdicts are memoised in the file given
with --memo, so a rerun costs nothing for pairs already asked.

Usage: GEMINI_API_KEY=... GROQ_API_KEY=... python scripts/cache_eval.py --memo memo.json"""
import argparse
import asyncio
import json
import math
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tomato import cache, config, upstream  # noqa: E402

VERIFY_MODEL = "openai/gpt-oss-20b"  # the gateway's cheapest model; --model measures another


async def embeddings(client, providers, texts, memo):
    todo = [t for t in texts if "e:" + t not in memo]
    provider = providers[config.EMBEDDING_PROVIDER]
    for start in range(0, len(todo), 40):
        batch = todo[start:start + 40]
        for attempt in range(5):
            response = await upstream._send(client, provider, "/embeddings", {
                "model": config.EMBEDDING_MODEL, "input": batch, "dimensions": config.EMBEDDING_DIM}, 30)
            if response.status_code != 429:
                break
            await asyncio.sleep(30)
        response.raise_for_status()
        for text, row in zip(batch, sorted(response.json()["data"], key=lambda r: r.get("index", 0))):
            memo["e:" + text] = row["embedding"]


async def verdict(client, providers, stored, asked, memo, run):
    messages = cache.verify_messages(asked, stored)
    key = f"v{run}:{VERIFY_MODEL}:" + json.dumps(messages)
    if key in memo:
        return memo[key]
    model = config.MODELS[VERIFY_MODEL]
    payload = upstream.shape_body(model, {"messages": messages, "temperature": 0}, False, 128)
    for attempt in range(6):
        try:
            data = await upstream.complete(client, providers[model.provider], payload, 20)
            break
        except upstream.UpstreamError:
            if attempt == 5:
                raise
            await asyncio.sleep(20)
    memo[key] = str(data["choices"][0]["message"].get("content") or "").strip().lower() == "yes"
    await asyncio.sleep(2)  # stay under free-tier requests per minute
    return memo[key]


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--memo", required=True)
    parser.add_argument("--runs", type=int, default=1, help="ask the model this many times per pair")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--model", default=VERIFY_MODEL)
    args = parser.parse_args()
    globals()["VERIFY_MODEL"] = args.model
    path = Path(args.memo)
    memo = json.loads(path.read_text()) if path.exists() else {}
    pairs = json.loads((ROOT / "tests/data/cache_pairs.json").read_text())
    providers = config.providers()
    async with httpx.AsyncClient() as client:
        try:
            await embeddings(client, providers, sorted({t for group in pairs.values() for p in group for t in p}), memo)
            for label, group in pairs.items():
                hits, rows = [0] * args.runs, []
                for stored, asked in group:
                    sim = cosine(memo["e:" + stored], memo["e:" + asked])
                    close = sim >= config.CACHE_THRESHOLD - 1e-6
                    exact = cache.same_question(asked, stored)
                    may = cache.may_match(asked, stored)
                    got = []
                    for run in range(args.runs):
                        hit = (exact and sim >= config.CACHE_THRESHOLD - cache.EXACT_SLACK) or (
                            close and may and await verdict(client, providers, stored, asked, memo, run))
                        hits[run] += bool(hit)
                        got.append(int(bool(hit)))
                    rows.append((sim, int(exact), int(may), got, stored, asked))
                print(f"{label}: {len(group)} pairs, hits per run {hits}, below threshold "
                      f"{sum(r[0] < config.CACHE_THRESHOLD for r in rows)}, vetoed {sum(not r[2] and not r[1] for r in rows)}")
                if args.verbose:
                    for sim, exact, may, got, stored, asked in rows:
                        print(f"  {sim:.3f} exact={exact} may={may} hit={''.join(map(str, got))} | {stored} || {asked}")
        finally:
            path.write_text(json.dumps(memo))


if __name__ == "__main__":
    asyncio.run(main())
