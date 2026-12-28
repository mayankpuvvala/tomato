"""Lets a service fall silent when it has nothing to do, so a serverless host can put it to sleep: the host
judges a service idle by what it sends, and a polling loop or an open database connection is enough to count.

Off unless IDLE_SLEEP_S is set. A web service is woken by its own requests. A worker has none, so it listens
on WAKE_PORT and the control plane calls it when a visitor arrives."""
import asyncio
import contextlib
import logging
import time

import httpx

log = logging.getLogger("tomato.idle")


class Idle:
    def __init__(self, after_s):
        self.after_s, self.last, self.busy = after_s, time.monotonic(), 0
        self._awake = asyncio.Event()
        self._awake.set()

    @property
    def asleep(self):
        return not self._awake.is_set()

    def touch(self):
        self.last = time.monotonic()
        self._awake.set()

    async def wait(self):
        """Loops call this before each round; it returns at once unless the service has gone quiet."""
        await self._awake.wait()

    @contextlib.contextmanager
    def working(self):
        self.busy += 1
        try:
            yield
        finally:
            self.busy -= 1

    async def watch(self, on_sleep):
        while True:
            await asyncio.sleep(min(self.after_s / 4, 5))
            if not self.asleep and not self.busy and time.monotonic() - self.last >= self.after_s:
                self._awake.clear()
                log.info("idle: closing connections")
                try:
                    await on_sleep()
                except Exception as exc:  # going quiet is a saving, never a reason to fall over
                    log.warning("could not go quiet: %s", type(exc).__name__)

    async def listen(self, port):
        async def handle(reader, writer):
            self.touch()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                await writer.drain()
            writer.close()

        return await asyncio.start_server(handle, None, port)  # every family: private networks may be IPv6


class Touch:
    """ASGI middleware: a request keeps the service awake, and the first one after a quiet spell runs on_wake."""

    def __init__(self, app, idle, on_wake=None):
        self.app, self.idle, self.on_wake = app, idle, on_wake

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        woke = self.idle.asleep
        self.idle.touch()
        with self.idle.working():
            if woke and self.on_wake:
                with contextlib.suppress(Exception):  # the request itself reports what is really wrong
                    await self.on_wake()
            try:
                await self.app(scope, receive, send)
            finally:
                self.idle.touch()


_pokes = {}  # url -> the call in flight


def poke(urls):
    """Wakes the workers without making anyone wait. The call itself wakes a sleeping one, so a slow or failed
    answer is fine."""
    async def one(url):
        async with httpx.AsyncClient(timeout=30) as client:
            for _ in range(3):
                with contextlib.suppress(httpx.HTTPError):
                    await client.get(url)
                    return
                await asyncio.sleep(2)

    for url in urls:
        if url not in _pokes or _pokes[url].done():
            _pokes[url] = asyncio.create_task(one(url))
