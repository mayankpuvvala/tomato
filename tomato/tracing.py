"""Best-effort, non-blocking event publishing. A full queue or a dead Redis drops events and counts them;
it never delays a request. Billing does not depend on this path (see usage_ledger)."""
import asyncio
import json
import logging

log = logging.getLogger("tomato.tracing")
TRACE_STREAM, SHADOW_STREAM = "traces", "shadow"
GROUPS = {TRACE_STREAM: "writers", SHADOW_STREAM: "shadow"}  # the consumer groups of tomato/workers


class Publisher:
    def __init__(self, redis, maxsize=10_000):
        self.redis = redis
        self.queue = asyncio.Queue(maxsize)
        self.dropped = 0
        self._task = None

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        try:
            await asyncio.wait_for(self.queue.join(), 2)
        except asyncio.TimeoutError:
            pass
        if self._task:
            self._task.cancel()

    def publish(self, event, stream=TRACE_STREAM):
        try:
            self.queue.put_nowait((stream, json.dumps(event, default=str)))
        except asyncio.QueueFull:
            self.dropped += 1

    async def _run(self):
        while True:
            batch = [await self.queue.get()]
            while len(batch) < 100 and not self.queue.empty():
                batch.append(self.queue.get_nowait())
            try:
                pipe = self.redis.pipeline(transaction=False)
                for stream, data in batch:
                    pipe.xadd(stream, {"data": data}, maxlen=100_000, approximate=True)
                await asyncio.wait_for(pipe.execute(), 1.0)
            except Exception as exc:  # any Redis problem: drop, count, carry on
                self.dropped += len(batch)
                log.warning("dropped %d events: %s", len(batch), type(exc).__name__)
            finally:
                for _ in batch:
                    self.queue.task_done()


async def backlog(redis):
    """{stream: (length, lag)}. Length includes processed entries still kept; lag is what the workers have not
    finished (not yet delivered plus unacknowledged), and is the length when no worker has ever connected."""
    out = {}
    for stream, name in GROUPS.items():
        length = await redis.xlen(stream)
        lag = length
        if await redis.exists(stream):
            for group in await redis.xinfo_groups(stream):
                if group["name"] == name and group.get("lag") is not None:
                    lag = int(group["lag"]) + int(group["pending"])
        out[stream] = (length, lag)
    return out
