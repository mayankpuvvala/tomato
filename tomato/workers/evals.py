"""Background jobs: eval runs and shadow traffic. Both call models only through the gateway."""
import asyncio
import json
import logging
import os
import re
import time

import httpx
import redis.asyncio as redis_async

from .. import config, db, guardrails, heartbeat, logs, tracing
from ..idle import Idle
from .trace import ensure_group

log = logging.getLogger("tomato.evals")


async def ask(client, body, attempts=4):
    """One pinned, uncached call. Retries 429/5xx because free tiers throttle."""
    headers = {"Authorization": f"Bearer {config.INTERNAL_API_KEY}",
               "X-Tomato-No-Fallback": "true", "X-Tomato-Cache": "off"}
    for attempt in range(attempts):
        start = time.perf_counter()
        response = await client.post(f"{config.GATEWAY_URL}/v1/chat/completions", json=body, headers=headers, timeout=90)
        latency = (time.perf_counter() - start) * 1000
        if response.status_code == 200:
            data = response.json()
            usage = data["usage"]
            model = config.MODELS[body["model"]]
            cost = model.cost_micro_inr(usage["prompt_tokens"], usage["completion_tokens"]) / 1_000_000
            return data["choices"][0]["message"].get("content") or "", latency, cost
        if response.status_code not in (429, 500, 502, 503) or attempt == attempts - 1:
            raise RuntimeError(f"gateway returned {response.status_code}: {response.text[:200]}")
        await asyncio.sleep(min(20, 2 ** (attempt + 1)))


def follows_schema(case, output):
    return guardrails.validate_json(output, case.get("schema"))[1] is None


def grade(case, output):
    expected, how = str(case.get("expected", "")), case.get("match", "contains")
    if how == "exact":
        return output.strip().casefold() == expected.strip().casefold()
    if how == "json_schema":  # the right shape is not enough when the case also says what the answer must contain
        return follows_schema(case, output) and expected.casefold() in output.casefold()
    return expected.casefold() in output.casefold()


async def run_eval(pool, client, run):
    summary = []
    for version in run["versions"]:
        for model in run["models"]:
            passed, latencies, cost, errors = 0, [], 0.0, 0
            schema_cases = schema_ok = 0
            cases = run["snapshot"]["cases"]
            for index, case in enumerate(cases):
                body = {"model": model, "temperature": 0, "messages": [],
                        "prompt": {"name": run["prompt_name"], "version": version, "variables": case.get("variables", {})}}
                if case.get("input"):
                    body["messages"] = [{"role": "user", "content": case["input"]}]
                output = latency = spent = error = None
                ok = valid = False
                schema_case = case.get("match") == "json_schema"
                try:
                    output, latency, spent = await ask(client, body)
                    ok = grade(case, output)
                    valid = schema_case and follows_schema(case, output)
                    latencies.append(latency)
                    cost += spent
                except Exception as exc:
                    error, errors = str(exc)[:300], errors + 1
                passed += ok
                schema_valid = valid if schema_case else None  # a failed call counts against compliance
                schema_cases += schema_case
                schema_ok += bool(schema_valid)
                await pool.execute(
                    "INSERT INTO eval_results (run_id, case_index, version, model, output, passed, latency_ms, cost_inr, "
                    "error, schema_valid) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)", run["id"], index, version, model,
                    guardrails.redact(output)[0] if output else output, ok, latency, spent, error, schema_valid)
            summary.append({"version": version, "model": model, "cases": len(cases),
                            "accuracy": passed / len(cases) if cases else 0,
                            "avg_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
                            "cost_inr": round(cost, 6), "errors": errors, "schema_cases": schema_cases,
                            "schema_compliance": schema_ok / schema_cases if schema_cases else None})
    return summary


async def next_run(pool, client):
    await pool.execute("UPDATE eval_runs SET status='queued' WHERE status='running' AND created_at < now() - interval '30 minutes'")
    run = await pool.fetchrow(
        "UPDATE eval_runs SET status='running' WHERE id = (SELECT id FROM eval_runs WHERE status='queued' "
        "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *")
    if not run:
        return False
    try:
        await pool.execute("DELETE FROM eval_results WHERE run_id=$1", run["id"])
        summary = await run_eval(pool, client, run)
        failed = all(s["errors"] == s["cases"] for s in summary)
        reason = await pool.fetchval(
            "SELECT error FROM eval_results WHERE run_id=$1 AND error IS NOT NULL ORDER BY id LIMIT 1", run["id"])
        await pool.execute("UPDATE eval_runs SET status=$2, summary=$3, error=$4, finished_at=now() WHERE id=$1",
                           run["id"], "failed" if failed else "done", summary, reason)
        # Measured quality feeds the best_quality routing policy.
        for model in run["models"]:
            rows = [s for s in summary if s["model"] == model and s["errors"] < s["cases"]]
            if rows:
                await pool.execute(
                    "INSERT INTO model_scores (model, quality) VALUES ($1,$2) "
                    "ON CONFLICT (model) DO UPDATE SET quality=$2, updated_at=now()",
                    model, max(s["accuracy"] for s in rows))
    except Exception as exc:
        log.exception("eval run %s failed", run["id"])
        await pool.execute("UPDATE eval_runs SET status='failed', error=$2 WHERE id=$1", run["id"], str(exc)[:500])
    return True


JUDGE_MODEL = os.environ.get("SHADOW_JUDGE_MODEL", "gemini-3.1-flash-lite")
JUDGE = ("Two replies to the same request follow. Rate from 0 to 10 how far they tell the user the same thing. "
         "Wording, length and politeness do not matter; facts, decisions and advice do. Reply with the number only.")


def rating(text):
    """The judge's 0..10 as 0..1, or None if it did not answer with such a number."""
    found = re.fullmatch(r"\s*(10|\d)(?:\s*/\s*10)?\s*\.?\s*", text or "")
    return int(found.group(1)) / 10 if found else None


async def same_meaning(client, first, second):
    try:
        verdict, _, _ = await ask(client, {"model": JUDGE_MODEL, "temperature": 0, "messages": [
            {"role": "system", "content": JUDGE},
            {"role": "user", "content": f"Reply A:\n{first}\n\nReply B:\n{second}"}]}, attempts=2)
    except Exception as exc:  # the replies are still worth keeping without a score
        log.warning("shadow judge failed: %s", type(exc).__name__)
        return None
    return rating(verdict)


async def shadow_job(pool, client, job):
    output = latency = cost = error = similarity = None
    try:
        output, latency, cost = await ask(client, {"model": job["shadow_model"], "messages": job["messages"]}, attempts=2)
        similarity = await same_meaning(client, job["primary_output"], guardrails.redact(output)[0])
    except Exception as exc:
        error = str(exc)[:300]
    await pool.execute(
        "INSERT INTO shadow_results (team_id, request_id, primary_model, shadow_model, primary_output, shadow_output, "
        "primary_latency_ms, shadow_latency_ms, primary_cost_inr, shadow_cost_inr, similarity, error, scored_by) "
        "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,'meaning')",
        job["team_id"], job["request_id"], job["primary_model"], job["shadow_model"], job["primary_output"],
        guardrails.redact(output)[0] if output else output, job["primary_latency_ms"], latency,
        job["primary_cost_inr"], cost, similarity, error)


async def shadow_loop(pool, client, redis, idle):
    consumer = f"shadow-{os.getpid()}"
    ready = False
    while True:
        try:
            await idle.wait()
            if not ready:
                await ensure_group(redis, tracing.SHADOW_STREAM, "shadow")
                ready = True
            reply = await redis.xreadgroup("shadow", consumer, {tracing.SHADOW_STREAM: ">"}, count=5, block=500)
            if not reply:
                await asyncio.sleep(0.3)
                continue
            with idle.working():
                for entry_id, fields in reply[0][1]:
                    await shadow_job(pool, client, json.loads(fields["data"]))
                    await redis.xack(tracing.SHADOW_STREAM, "shadow", entry_id)
            idle.touch()
        except Exception as exc:
            log.warning("shadow loop retrying: %s", type(exc).__name__)
            ready = False
            await asyncio.sleep(1)


async def eval_loop(pool, client, idle):
    while True:
        try:
            await idle.wait()
            with idle.working():
                ran = await next_run(pool, client)
            if ran:
                idle.touch()
            else:
                await asyncio.sleep(1)
        except Exception as exc:
            log.warning("eval loop retrying: %s", type(exc).__name__)
            await asyncio.sleep(2)


async def pulse(pool, redis, idle):
    """Separate from the loops: one eval run can take many minutes and the worker is still healthy."""
    while True:
        await idle.wait()
        try:
            await asyncio.wait_for(asyncio.gather(pool.fetchval("SELECT 1"), redis.ping()), 5)
            heartbeat.beat("evals")
        except Exception as exc:
            log.warning("eval worker unhealthy: %s", type(exc).__name__)
        await asyncio.sleep(5)


async def main():
    logs.setup("eval-worker")
    log.info("started")
    if not config.INTERNAL_API_KEY:
        raise SystemExit("INTERNAL_API_KEY must be set")
    pool = await db.connect(size=5)
    redis = redis_async.from_url(config.TRACE_REDIS_URL, decode_responses=True)
    idle = Idle(config.IDLE_SLEEP_S if config.WAKE_PORT else 0)
    if idle.after_s:
        async def go_quiet():
            await asyncio.sleep(2)  # let the round in progress finish
            await redis.connection_pool.disconnect()

        server = await idle.listen(config.WAKE_PORT)
        watcher = asyncio.create_task(idle.watch(go_quiet))  # held so they are not collected
    async with httpx.AsyncClient() as client:
        await asyncio.gather(eval_loop(pool, client, idle), shadow_loop(pool, client, redis, idle),
                             pulse(pool, redis, idle))


if __name__ == "__main__":
    asyncio.run(main())
