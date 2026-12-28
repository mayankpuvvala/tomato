"""Moves trace events from the Redis stream to Postgres. At-least-once: ack only after the insert,
reclaim events abandoned by a dead worker, and make inserts idempotent on request_id."""
import asyncio
import json
import logging
import os
from datetime import datetime, timezone

import asyncpg
import redis.asyncio as redis_async

from .. import config, db, heartbeat, logs, tracing
from ..idle import Idle

log = logging.getLogger("tomato.trace")
GROUP = "writers"


async def ensure_group(redis, stream, group):
    try:
        await redis.xgroup_create(stream, group, id="0", mkstream=True)
    except redis_async.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def write(pool, event):
    await pool.execute(
        "INSERT INTO traces (request_id, team_id, correlation_id, created_at, latency_ms, cost_inr, status, "
        "cache_hit, fallback, data) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT (request_id) DO NOTHING",
        event["request_id"], event.get("team_id"), event.get("correlation_id"),
        datetime.fromtimestamp(event["created_at"], timezone.utc), event.get("latency_ms"), event.get("cost_inr"),
        event.get("status"), event.get("cache_hit"), event.get("fallback"), event)


async def main():
    logs.setup("trace-worker")
    log.info("started")
    pool = await db.connect(size=5)
    redis = redis_async.from_url(config.TRACE_REDIS_URL, decode_responses=True)
    consumer = f"trace-{os.getpid()}"
    ready = False
    idle = Idle(config.IDLE_SLEEP_S if config.WAKE_PORT else 0)
    if idle.after_s:
        async def go_quiet():
            await asyncio.sleep(2)  # let the round in progress finish
            await redis.connection_pool.disconnect()

        server = await idle.listen(config.WAKE_PORT)
        watcher = asyncio.create_task(idle.watch(go_quiet))  # held so they are not collected
    while True:
        try:
            await idle.wait()
            if not ready:
                await ensure_group(redis, tracing.TRACE_STREAM, GROUP)
                ready = True
            stale = await redis.xautoclaim(tracing.TRACE_STREAM, GROUP, consumer, min_idle_time=30_000, count=100)
            entries = list(stale[1])
            if not entries:
                reply = await redis.xreadgroup(GROUP, consumer, {tracing.TRACE_STREAM: ">"}, count=100, block=500)
                entries = reply[0][1] if reply else []
            if not entries:
                await pool.fetchval("SELECT 1")  # an idle worker that cannot write is not healthy
                await asyncio.sleep(0.1)
            if entries:
                idle.touch()
            for entry_id, fields in entries:
                try:
                    await write(pool, json.loads(fields["data"]))
                except (KeyError, ValueError, TypeError, asyncpg.DataError, asyncpg.IntegrityConstraintViolationError):
                    log.error("discarding unwritable event %s", entry_id)  # otherwise it blocks the queue forever
                await redis.xack(tracing.TRACE_STREAM, GROUP, entry_id)
            heartbeat.beat("trace")
        except Exception as exc:  # database or Redis down: events stay pending and are retried
            log.warning("trace worker retrying: %s", type(exc).__name__)
            ready = False
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
