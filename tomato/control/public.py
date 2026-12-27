"""The public front page's API: wake the services, try the gateway and the refund agent, read-only dashboard.

Only on when PUBLIC_DEMO=true. Keys and tokens stay on the server. Spending is bounded by the demo team's budget
and rate limit at the gateway, the message length here and the agent's own off-topic guard."""
import asyncio
import collections
import time

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import config, db, routing

TEAM = "demo-playground"
PROMPTS = "^(|sandbox_reply|order_status_reply|complaint_triage|refund_decision)$"  # the saved prompts a visitor may use
router = APIRouter(prefix="/api/demo")
_hits = collections.deque()
_edits = collections.deque()

# What a visitor may change, and only on the sandbox team: the ceilings here keep the spend small.
SANDBOX_PROMPT = "sandbox_reply"
SANDBOX_TEXT = "You are Tomato's support assistant. Answer in one short sentence."
MAX_BUDGET_INR, MAX_RPM, RESET_AFTER_S, MAX_VERSIONS = 10.0, 30, 900, 30
DEFAULTS = {"routing_policy": "cheapest", "blocked_topics": ["gambling", "politics"], "budget_inr": MAX_BUDGET_INR,
            "cache_enabled": True, "rpm": MAX_RPM}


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
    await _expire(request.app)
    headers = {"Authorization": "Bearer " + await _team_key(request.app)}
    if body.prompt == SANDBOX_PROMPT:
        await _sandbox(request.app)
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


class Policy(BaseModel):
    routing_policy: str = Field(pattern="^(" + "|".join(routing.POLICIES) + ")$")
    blocked_topics: list[str] = Field(max_length=5)
    budget_inr: float = Field(ge=0, le=MAX_BUDGET_INR)
    rpm: int = Field(ge=1, le=MAX_RPM)
    cache_enabled: bool


class PromptText(BaseModel):
    text: str = Field(min_length=1, max_length=400)


class Version(BaseModel):
    version: int = Field(ge=1)


def _edit_limit():
    now = time.monotonic()
    while _edits and now - _edits[0] > 60:
        _edits.popleft()
    if len(_edits) >= 30:
        raise HTTPException(429, "too many changes; try again in a minute")
    _edits.append(now)


async def _apply(pool, team_id, values):
    await pool.execute("UPDATE teams SET routing_policy=$2, blocked_topics=$3, budget_inr=$4, cache_enabled=$5 "
                       "WHERE id=$1", team_id, values["routing_policy"], values["blocked_topics"],
                       values["budget_inr"], values["cache_enabled"])
    await pool.execute("UPDATE api_keys SET rpm=$2 WHERE team_id=$1 AND NOT revoked", team_id, values["rpm"])


async def _sandbox(app):
    """The sandbox team and its prompt, made on first use."""
    await _team_key(app)
    pool = app.state.pool
    team_id = await pool.fetchval("SELECT id FROM teams WHERE name=$1", TEAM)
    async with pool.acquire() as conn, conn.transaction():
        prompt_id = await conn.fetchval(
            "INSERT INTO prompts (name) VALUES ($1) ON CONFLICT (name) DO NOTHING RETURNING id", SANDBOX_PROMPT)
        if prompt_id:
            await conn.execute("INSERT INTO prompt_versions (prompt_id, version, messages) VALUES ($1,1,$2)",
                               prompt_id, _messages(SANDBOX_TEXT))
    return team_id, await pool.fetchval("SELECT id FROM prompts WHERE name=$1", SANDBOX_PROMPT)


def _messages(text):
    return [{"role": "system", "content": text}, {"role": "user", "content": "{{question}}"}]


async def _reset(app):
    team_id, prompt_id = await _sandbox(app)
    pool = app.state.pool
    await _apply(pool, team_id, DEFAULTS)
    await pool.execute("UPDATE prompts SET production_version=1 WHERE id=$1", prompt_id)
    await pool.execute("DELETE FROM prompt_versions WHERE prompt_id=$1 AND version>1", prompt_id)
    app.state.demo_changed = None


async def _expire(app):
    """One visitor's settings must not greet the next one."""
    changed = getattr(app.state, "demo_changed", None)
    if changed and time.monotonic() - changed > RESET_AFTER_S:
        await _reset(app)


@router.get("/panel")
async def panel(request: Request):
    _check()
    app = request.app
    await _expire(app)
    team_id, prompt_id = await _sandbox(app)
    pool = app.state.pool
    team = await pool.fetchrow("SELECT routing_policy, blocked_topics, budget_inr, cache_enabled FROM teams "
                               "WHERE id=$1", team_id)
    rpm = await pool.fetchval("SELECT MAX(rpm) FROM api_keys WHERE team_id=$1 AND NOT revoked", team_id)
    versions = await pool.fetch("SELECT version, messages FROM prompt_versions WHERE prompt_id=$1 ORDER BY version",
                                prompt_id)
    return {**dict(team), "budget_inr": float(team["budget_inr"]), "rpm": rpm, "team": TEAM,
            "production_version": await pool.fetchval("SELECT production_version FROM prompts WHERE id=$1", prompt_id),
            "versions": [{"version": v["version"], "text": v["messages"][0]["content"]} for v in versions]}


@router.post("/panel/policy")
async def set_policy(body: Policy, request: Request):
    _check()
    _edit_limit()
    team_id, _ = await _sandbox(request.app)
    topics = [t.strip()[:40] for t in body.blocked_topics if t.strip()]
    await _apply(request.app.state.pool, team_id, {**body.model_dump(), "blocked_topics": topics})
    request.app.state.demo_changed = time.monotonic()
    return await panel(request)


@router.post("/panel/prompt")
async def save_prompt(body: PromptText, request: Request):
    """A new version, saved and promoted: the next request uses it, with no deploy."""
    _check()
    _edit_limit()
    _, prompt_id = await _sandbox(request.app)
    async with request.app.state.pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT 1 FROM prompts WHERE id=$1 FOR UPDATE", prompt_id)
        version = 1 + await conn.fetchval("SELECT MAX(version) FROM prompt_versions WHERE prompt_id=$1", prompt_id)
        if version > MAX_VERSIONS:
            raise HTTPException(409, "too many versions; press Reset to start again")
        await conn.execute("INSERT INTO prompt_versions (prompt_id, version, messages) VALUES ($1,$2,$3)",
                           prompt_id, version, _messages(body.text))
        await conn.execute("UPDATE prompts SET production_version=$2 WHERE id=$1", prompt_id, version)
    request.app.state.demo_changed = time.monotonic()
    return await panel(request)


@router.post("/panel/promote")
async def promote(body: Version, request: Request):
    _check()
    _edit_limit()
    _, prompt_id = await _sandbox(request.app)
    pool = request.app.state.pool
    if not await pool.fetchval("SELECT 1 FROM prompt_versions WHERE prompt_id=$1 AND version=$2",
                               prompt_id, body.version):
        raise HTTPException(404, "no such version")
    await pool.execute("UPDATE prompts SET production_version=$2 WHERE id=$1", prompt_id, body.version)
    request.app.state.demo_changed = time.monotonic()
    return await panel(request)


@router.post("/panel/key")
async def new_key(request: Request):
    """A key of the sandbox team, so a visitor can call the gateway from their own machine. The team's budget
    and rate limit bound what it can spend."""
    _check()
    _edit_limit()
    team_id, _ = await _sandbox(request.app)
    pool = request.app.state.pool
    rpm = await pool.fetchval("SELECT MAX(rpm) FROM api_keys WHERE team_id=$1 AND NOT revoked", team_id)
    _, key = await db.create_key(pool, team_id, rpm or MAX_RPM)
    return {"api_key": key, "gateway": config.env("PUBLIC_GATEWAY_URL", _urls()[0])}


@router.post("/panel/reset")
async def reset(request: Request):
    _check()
    _edit_limit()
    await _reset(request.app)
    return await panel(request)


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
