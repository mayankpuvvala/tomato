"""The public front page's API: wake the services, try the gateway and the refund agent, read-only dashboard.

Only on when PUBLIC_DEMO=true. Keys and tokens stay on the server. Spending is bounded by the demo team's budget
and rate limit at the gateway, the message length here and the agent's own off-topic guard."""
import asyncio
import collections
import time

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import config, db

TEAM = "demo-playground"
PROMPTS = "^(|order_status_reply|complaint_triage|refund_decision)$"  # the saved prompts a visitor may use
router = APIRouter(prefix="/api/demo")
_hits = collections.deque()


def enabled():
    return config.flag("PUBLIC_DEMO")


def _urls():
    return config.GATEWAY_URL.rstrip("/"), config.env("AGENT_URL", "http://localhost:8002").rstrip("/")


def _limit():
    """One shared ceiling per minute for everything that can spend money through this page."""
    now = time.monotonic()
    while _hits and now - _hits[0] > 60:
        _hits.popleft()
    if len(_hits) >= int(config.env("PUBLIC_DEMO_RPM", "20")):
        raise HTTPException(429, "the demo is busy; try again in a minute")
    _hits.append(now)


def _check():
    if not enabled():
        raise HTTPException(404, "not found")


async def _team_key(app):
    """A key for the demo team, made once per process; keys of earlier processes are revoked."""
    async with app.state.demo_lock:
        if app.state.demo_key:
            return app.state.demo_key
        pool = app.state.pool
        team_id = await pool.fetchval("SELECT id FROM teams WHERE name=$1", TEAM)
        if not team_id:
            team, _ = await db.create_team(pool, TEAM, budget_inr=float(config.env("PUBLIC_DEMO_BUDGET_INR", "10")),
                                           blocked_topics=["gambling", "politics"])
            team_id = team["id"]
        await pool.execute("UPDATE api_keys SET revoked=TRUE WHERE team_id=$1", team_id)
        _, app.state.demo_key = await db.create_key(pool, team_id, 30)
        return app.state.demo_key


async def _ready(client, url):
    """A sleeping service wakes on the first request, which may itself fail; keep asking for a while."""
    deadline = time.monotonic() + 60
    while True:
        try:
            if (await client.get(url + "/healthz")).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(2)


@router.get("/wake")
async def wake():
    _check()
    async with httpx.AsyncClient(timeout=30) as client:
        gateway, agent = await asyncio.gather(*(_ready(client, url) for url in _urls()))
    return {"gateway": gateway, "agent": agent, "control": True}


class Ask(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    fail_provider: str = Field("", pattern="^(|gemini|groq|openai)$")
    prompt: str = Field("", pattern=PROMPTS)


@router.post("/chat")
async def chat(body: Ask, request: Request):
    _check()
    _limit()
    headers = {"Authorization": "Bearer " + await _team_key(request.app)}
    if body.fail_provider:
        headers["X-Tomato-Chaos"] = "fail-provider=" + body.fail_provider
    payload = {"model": "auto", "max_tokens": 300, "messages": [{"role": "user", "content": body.message}]}
    if body.prompt:  # the registry's production version supplies the messages
        payload.update(messages=[], prompt={"name": body.prompt, "variables": {"question": body.message}})
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(_urls()[0] + "/v1/chat/completions", headers=headers, json=payload)
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "the gateway did not answer; try again in a few seconds")
    if response.status_code != 200:
        raise HTTPException(response.status_code, data.get("error", {}).get("message", "request refused"))
    h = response.headers
    return {"reply": data["choices"][0]["message"].get("content") or "", "provider": h.get("x-tomato-provider"),
            "model": h.get("x-tomato-model"), "cache": h.get("x-tomato-cache"),
            "fallback": h.get("x-tomato-fallback") == "true", "overhead_ms": h.get("x-tomato-overhead-ms"),
            "total_ms": round((time.perf_counter() - started) * 1000), "request_id": h.get("x-request-id")}


class Turn(BaseModel):
    session_id: str = Field(min_length=8, max_length=60)
    message: str = Field(min_length=1, max_length=500)


@router.post("/agent")
async def agent(body: Turn):
    _check()
    _limit()
    token = config.env("AGENT_TOKEN", "")
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            response = await client.post(_urls()[1] + "/chat", json={"session_id": "web-" + body.session_id,
                                                                     "message": body.message},
                                         headers={"Authorization": "Bearer " + token} if token else {})
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "the refund agent did not answer; try again in a few seconds")
    if response.status_code != 200:
        raise HTTPException(response.status_code, "the refund agent could not answer; try again")
    return {"reply": data["reply"], "tools": [c["name"] for c in data["tool_calls"]]}
