"""Runs the gateway. On Linux with several workers, each one listens on its own SO_REUSEPORT socket.

uvicorn's built-in workers share one socket, and whichever worker wakes first accepts, so long-lived client
connections pile up on a few of them while others idle. With one socket each, the kernel spreads new
connections evenly, which lowers tail latency under concurrent streams."""
import multiprocessing
import os
import signal
import socket
import sys
import time

import uvicorn

APP = "tomato.gateway.app:app"


def serve(host, port):
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.create_server((host, port), family=family, backlog=2048, reuse_port=True)
    uvicorn.Server(uvicorn.Config(APP, access_log=False, log_level="warning")).run(sockets=[sock])


def supervise(host, port, workers):
    context = multiprocessing.get_context("spawn")
    stopping = []
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stopping.append(True))

    def start():
        process = context.Process(target=serve, args=(host, port))
        process.start()
        return process

    processes = [start() for _ in range(workers)]
    while not stopping:
        time.sleep(1)  # also the pause between restarts of a worker that keeps failing
        processes = [p if p.is_alive() or stopping else start() for p in processes]
    for process in processes:
        process.terminate()  # SIGTERM: uvicorn finishes open requests first
    for process in processes:
        process.join()


def main():
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("GATEWAY_PORT") or os.environ.get("PORT") or 8000)
    workers = int(os.environ.get("WEB_CONCURRENCY") or 1)
    if workers > 1 and sys.platform.startswith("linux"):
        supervise(host, port, workers)
    else:
        uvicorn.run(APP, host=host, port=port, workers=workers, access_log=False, log_level="warning")

