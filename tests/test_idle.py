"""Serverless hosting: a quiet service must stop talking to Redis and Postgres, and a visitor must wake it."""
import asyncio
import time

import httpx

from tomato.devstack import DevStack, free_port
from tomato.idle import Idle


def test_goes_quiet_only_when_idle_and_wakes_on_a_call():
    async def run():
        idle, slept, port = Idle(0.2), [], free_port()

        async def on_sleep():
            slept.append(True)

        server = await idle.listen(port)
        watcher = asyncio.create_task(idle.watch(on_sleep))
        with idle.working():
            await asyncio.sleep(0.5)
            assert not idle.asleep  # a long job is not idleness
        await asyncio.sleep(0.5)
        assert idle.asleep and slept
        async with httpx.AsyncClient() as client:
            assert (await client.get(f"http://127.0.0.1:{port}/")).status_code == 200
        assert not idle.asleep
        watcher.cancel()
        server.close()

    asyncio.run(run())


def test_workers_drop_their_connections_and_return_when_woken():
    ports = {"trace": free_port(), "evals": free_port()}
    with DevStack() as stack:
        for name, module in (("trace", "tomato.workers.trace"), ("evals", "tomato.workers.evals")):
            stack.processes[name][0].kill()
            stack.env = {**stack.env, "IDLE_SLEEP_S": "2", "WAKE_PORT": str(ports[name])}
            stack._spawn(name, ["-m", module])
        deadline = time.time() + 60
        while "idle: closing connections" not in stack.log("trace") or \
                "idle: closing connections" not in stack.log("evals"):
            assert time.time() < deadline, stack.log("trace")[-2000:] + stack.log("evals")[-2000:]
            time.sleep(0.5)

        headers = {"Authorization": f"Bearer {stack.new_team()}"}
        sent = httpx.post(stack.gateway + "/v1/chat/completions", headers=headers, timeout=30,
                          json={"model": "auto", "messages": [{"role": "user", "content": "while you slept"}]})
        request_id = sent.headers["x-request-id"]

        def stored():
            traces = httpx.get(stack.control + "/admin/traces?limit=50", timeout=20,
                               headers={"Authorization": f"Bearer {stack.admin_token}"}).json()
            return request_id in str(traces)

        time.sleep(2)
        assert not stored()  # parked: the event waits in Redis
        httpx.get(f"http://127.0.0.1:{ports['trace']}/", timeout=10)
        deadline = time.time() + 30
        while not stored():
            assert time.time() < deadline, stack.log("trace")[-2000:]
            time.sleep(0.5)
