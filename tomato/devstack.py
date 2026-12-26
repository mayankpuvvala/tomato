"""Runs the whole platform locally without Docker: temporary Postgres (pgserver), Redis (fakeredis) and every
service as its own process. Mock providers by default; `--real` uses the provider keys in the environment.

    python -m tomato.devstack [--real]
"""
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pgserver

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DevStack:
    def __init__(self, env=None, mock=True, ports=None):
        self.extra, self.use_mock, self.fixed = env or {}, mock, ports or {}
        self.processes = {}

    def __enter__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tomato-"))
        try:
            self._start()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _start(self):
        names = ("redis", "mock", "gateway", "control", "agent")
        port = {n: self.fixed.get(n) or free_port() for n in names}
        self.pg = pgserver.get_server(self.dir / "pg", cleanup_mode="stop")
        self.gateway, self.control, self.agent, self.mock = (
            f"http://127.0.0.1:{port[n]}" for n in ("gateway", "control", "agent", "mock"))
        self.admin_token = secrets.token_urlsafe(24)
        env = {k: v for k, v in os.environ.items()}
        env.update({
            "PYTHONPATH": str(ROOT), "HOST": "127.0.0.1", "DATABASE_URL": self.pg.get_uri(),
            "REDIS_URL": f"redis://127.0.0.1:{port['redis']}/0", "ENABLE_EVAL_HOOKS": "true",
            "ADMIN_TOKEN": self.admin_token, "INTERNAL_API_KEY": "tomato_team_internal_" + secrets.token_urlsafe(16),
            "GATEWAY_URL": self.gateway, "AGENT_URL": self.agent, "GATEWAY_PORT": str(port["gateway"]), "CONTROL_PORT": str(port["control"]),
            "AGENT_PORT": str(port["agent"]), "MOCK_PORT": str(port["mock"]), "AUTH_CACHE_S": "0",
            "AGENT_DB": str(self.dir / "orders.db"), "BACKOFF_BASE_S": "0.05",
            "HEARTBEAT_DIR": str(self.dir),
        })
        if self.use_mock:
            for key in list(env):
                if key.upper().startswith(("GEMINI", "GROQ", "OPENAI")):
                    del env[key]
            env.update({"GEMINI_BASE_URL": f"{self.mock}/gemini/v1", "GROQ_BASE_URL": f"{self.mock}/groq/v1",
                        "GEMINI_API_KEY": "mock", "GROQ_API_KEY": "mock"})
        env.update(self.extra)
        self.env = env
        self._spawn("redis", ["-m", "tomato.devredis", str(port["redis"])])
        self._wait_port(port["redis"], "redis")
        if self.use_mock:
            self._spawn("mock", ["-m", "tomato.mockprovider"])
            self._wait_port(port["mock"], "mock")
        self._spawn("gateway", ["-m", "tomato.gateway"])
        self._wait_http(self.gateway + "/healthz", "gateway")
        self._spawn("control", ["-m", "tomato.control"])
        self._wait_http(self.control + "/healthz", "control")
        self._spawn("trace", ["-m", "tomato.workers.trace"])
        self._spawn("evals", ["-m", "tomato.workers.evals"])
        env["AGENT_API_KEY"] = self._agent_key()  # via the admin API, so it works with eval hooks off
        self._spawn("agent", ["-m", "tomato.agent"])
        self._wait_http(self.agent + "/healthz", "agent")

    def _agent_key(self):
        headers = {"Authorization": f"Bearer {self.admin_token}"}
        team = httpx.post(f"{self.control}/admin/teams", json={"name": "refund-agent"}, headers=headers, timeout=20)
        team.raise_for_status()
        key = httpx.post(f"{self.control}/admin/teams/{team.json()['id']}/keys", json={"rpm": 1000},
                         headers=headers, timeout=20)
        key.raise_for_status()
        return key.json()["api_key"]

    def _spawn(self, name, args):
        log = open(self.dir / f"{name}.log", "wb")
        self.processes[name] = (subprocess.Popen([sys.executable, *args], cwd=ROOT, env=self.env,
                                                 stdout=log, stderr=subprocess.STDOUT), log)

    def log(self, name):
        return (self.dir / f"{name}.log").read_text(errors="replace")

    def _wait(self, check, name, seconds=60):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if self.processes[name][0].poll() is not None:
                break
            try:
                if check():
                    return
            except (OSError, httpx.HTTPError):
                pass
            time.sleep(0.2)
        raise RuntimeError(f"{name} did not start:\n{self.log(name)[-3000:]}")

    def _wait_port(self, port, name):
        self._wait(lambda: socket.create_connection(("127.0.0.1", port), 1).close() or True, name)

    def _wait_http(self, url, name):
        self._wait(lambda: httpx.get(url, timeout=2).status_code == 200, name)

    def __exit__(self, *_):
        for process, log in self.processes.values():
            process.kill()
            process.wait(10)
            log.close()
        self.processes = {}
        if getattr(self, "pg", None):
            try:
                self.pg.cleanup()
            except Exception:
                pass
        shutil.rmtree(self.dir, ignore_errors=True)

    # helpers for tests and demos
    def new_team(self, rpm=None, budget_inr=None, blocked_topics=None):
        body = {k: v for k, v in (("rpm", rpm), ("budget_inr", budget_inr), ("blocked_topics", blocked_topics)) if v is not None}
        response = httpx.post(self.gateway + "/api/eval/team", json=body, timeout=20)
        response.raise_for_status()
        return response.json()["api_key"]

    def mock_reset(self):
        httpx.post(self.mock + "/__reset", timeout=10).raise_for_status()

    def mock_set(self, provider, **settings):
        httpx.post(self.mock + "/__control", json={"provider": provider, **settings}, timeout=10).raise_for_status()

    def mock_requests(self):
        return httpx.get(self.mock + "/__requests", timeout=10).json()


if __name__ == "__main__":
    real = "--real" in sys.argv
    with DevStack(mock=not real, ports={"gateway": 8000, "control": 8001, "agent": 8002}) as stack:
        print(f"gateway {stack.gateway}\ncontrol {stack.control}  (admin token: {stack.admin_token})\n"
              f"agent   {stack.agent}\nproviders: {'real' if real else 'mock ' + stack.mock}\nlogs    {stack.dir}\n"
              "Ctrl+C to stop.", flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
