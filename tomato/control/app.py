"""Control plane API + admin UI. ADMIN_TOKEN is the super admin; each team also has a token limited to itself."""
import asyncio
import contextlib
import hmac
from pathlib import Path

from typing import Literal

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..bodylimit import BodyLimit
from ..idle import Idle, Touch, poke
from .. import config, db, errors, guardrails, logs, mcp_server, queries, routing
from . import public

_mcp_app = mcp_server.mcp.streamable_http_app()


@contextlib.asynccontextmanager
async def lifespan(app):
    app.state.pool = await db.connect(size=10)
    mcp_server.set_pool(app.state.pool)
    app.state.demo_key, app.state.demo_lock = None, asyncio.Lock()
    async def go_quiet():  # asleep, it could not undo a visitor's settings later
        if getattr(app.state, "demo_changed", None):
            await public._reset(app)

    watcher = asyncio.create_task(idle.watch(go_quiet)) if idle.after_s else None
    async with mcp_server.mcp.session_manager.run():
        yield
    if watcher:
        watcher.cancel()
    await app.state.pool.close()


app = FastAPI(title="Tomato AI Control Plane", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(BodyLimit)
idle = Idle(config.IDLE_SLEEP_S)
if idle.after_s:
    app.add_middleware(Touch, idle=idle)
logs.setup("control")
logs.request_logger(app)
errors.install(app)
app.include_router(public.router)


@app.exception_handler(asyncpg.DataError)  # out-of-range numbers, NUL characters: the caller's mistake, not a 500
async def bad_value(request, exc):
    return errors.response(422, "a value is out of range or not valid text")


def _token(request):
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else ""


def _is_super(token):
    return bool(config.ADMIN_TOKEN) and hmac.compare_digest(token.encode(), config.ADMIN_TOKEN.encode())


async def caller(request: Request):
    """None for the super admin, else the id of the only team this token may see."""
    token = _token(request)
    if _is_super(token):
        return None
    if token == "guest" and public.enabled():  # visitors of the public page: see everything, change nothing
        if request.method != "GET":
            raise HTTPException(403, "this is a read-only view")
        return None
    team_id = token and await app.state.pool.fetchval(
        "SELECT id FROM teams WHERE admin_token_hash=$1", db.hash_key(token))
    if not team_id:
        raise HTTPException(401, "invalid admin token")
    return team_id


def require_super(who=Depends(caller)):
    if who is not None:
        raise HTTPException(403, "super admin only")


def own(who, team_id):
    if who is not None and who != team_id:
        raise HTTPException(403, "not your team")


class ModelPct(BaseModel):
    model: str
    pct: float = Field(ge=0, le=100)


class TeamIn(BaseModel):
    name: str
    budget_inr: float | None = Field(None, ge=0)
    token_budget: int | None = Field(None, ge=0)
    routing_policy: str = "cheapest"
    blocked_topics: list[str] = []
    cache_enabled: bool = True
    cache_threshold: float | None = Field(None, ge=0, le=1)
    cache_ttl_s: int | None = Field(None, ge=1)


class TeamPatch(BaseModel):
    budget_inr: float | None = Field(None, ge=0)
    token_budget: int | None = Field(None, ge=0)
    routing_policy: str | None = None
    routes: dict[str, str] | None = None
    allowed_models: list[str] | None = None
    blocked_topics: list[str] | None = None
    cache_enabled: bool | None = None
    cache_threshold: float | None = Field(None, ge=0, le=1)
    cache_ttl_s: int | None = Field(None, ge=1)
    shadow: ModelPct | None = None
    ab: ModelPct | None = None


SUPER_FIELDS = {"budget_inr", "token_budget", "shadow"}  # they spend platform or team money


def _available(model):
    """Whether the model's provider has a key. A control plane deployed without any provider key cannot tell, so
    it allows everything and the gateway refuses at call time."""
    configured = config.providers()
    return not configured or config.MODELS[model].provider in configured


def _check(values):
    policies = [values.get("routing_policy"), *(values.get("routes") or {}).values()]
    if any(p is not None and p not in routing.POLICIES for p in policies):
        raise HTTPException(400, f"routing policy must be one of {routing.POLICIES}")
    models = [*(values.get("allowed_models") or []),
              *[values[k]["model"] for k in ("shadow", "ab") if values.get(k)]]
    if any(m not in config.MODELS for m in models):
        raise HTTPException(400, f"model must be one of {list(config.MODELS)}")
    pinned = [values[k]["model"] for k in ("shadow", "ab") if values.get(k)]
    if any(not _available(m) for m in pinned):
        raise HTTPException(400, "that model's provider has no API key configured")
    allowed = values.get("allowed_models")
    if allowed and not any(_available(m) for m in allowed):
        raise HTTPException(400, "none of the allowed models has a configured provider; the team could not be served")


def _team(row):
    out = dict(row)
    out.pop("admin_token_hash", None)
    out["budget_inr"] = float(out["budget_inr"])
    out["created_at"] = out["created_at"].isoformat()
    return out


@app.post("/admin/teams", dependencies=[Depends(require_super)])
async def create_team(body: TeamIn):
    _check(body.model_dump())
    team, admin_token = await db.create_team(app.state.pool, **body.model_dump())
    return {**_team(team), "admin_token": admin_token}


@app.get("/admin/me")
async def me(who=Depends(caller)):
    return {"role": "super_admin" if who is None else "team_admin", "team_id": who}


@app.get("/admin/teams", dependencies=[Depends(require_super)])
async def list_teams():
    rows = await app.state.pool.fetch("SELECT * FROM teams ORDER BY id")
    return [_team(r) for r in rows]


@app.get("/admin/teams/{team_id}")
async def get_team(team_id: int, who=Depends(caller)):
    own(who, team_id)
    row = await app.state.pool.fetchrow("SELECT * FROM teams WHERE id=$1", team_id)
    if not row:
        raise HTTPException(404, "no such team")
    return _team(row)


@app.patch("/admin/teams/{team_id}")
async def patch_team(team_id: int, body: TeamPatch, who=Depends(caller)):
    own(who, team_id)
    values = body.model_dump(exclude_unset=True)
    if who is not None and SUPER_FIELDS & values.keys():
        raise HTTPException(403, "only the super admin can change budgets or shadow traffic")
    _check(values)
    nullable = {"token_budget", "shadow", "ab"}
    values = {k: v for k, v in values.items() if v is not None or k in nullable}
    if values:
        # Column names come from the TeamPatch model, never from raw input.
        assignments = ", ".join(f"{column}=${i}" for i, column in enumerate(values, start=2))
        await app.state.pool.execute(f"UPDATE teams SET {assignments} WHERE id=$1", team_id, *values.values())
    return await get_team(team_id, who)


class KeyIn(BaseModel):
    rpm: int | None = Field(None, ge=0)


@app.post("/admin/teams/{team_id}/keys")
async def add_key(team_id: int, body: KeyIn | None = None, who=Depends(caller)):
    own(who, team_id)
    if not await app.state.pool.fetchval("SELECT 1 FROM teams WHERE id=$1", team_id):
        raise HTTPException(404, "no such team")
    rpm = body.rpm if body else None
    if who is not None and rpm is not None and rpm > config.DEFAULT_RPM:
        raise HTTPException(403, f"only the super admin can set more than {config.DEFAULT_RPM} requests per minute")
    key_id, key = await db.create_key(app.state.pool, team_id, rpm)
    return {"id": key_id, "api_key": key}


@app.get("/admin/teams/{team_id}/keys")
async def list_keys(team_id: int, who=Depends(caller)):
    own(who, team_id)
    rows = await app.state.pool.fetch("SELECT id, prefix, rpm, revoked FROM api_keys WHERE team_id=$1 ORDER BY id", team_id)
    return [dict(r) for r in rows]


@app.delete("/admin/keys/{key_id}")
async def revoke_key(key_id: int, who=Depends(caller)):
    team_id = await app.state.pool.fetchval("SELECT team_id FROM api_keys WHERE id=$1", key_id)
    if team_id is None:
        raise HTTPException(404, "no such key")
    own(who, team_id)
    await app.state.pool.execute("UPDATE api_keys SET revoked=TRUE WHERE id=$1", key_id)
    return {"revoked": key_id}


@app.get("/admin/teams/{team_id}/usage")
async def team_usage(team_id: int, who=Depends(caller)):
    own(who, team_id)
    result = await queries.usage(app.state.pool, team_id)
    if result is None:
        raise HTTPException(404, "no such team")
    return result


class Message(BaseModel):
    role: str
    content: str


class PromptIn(BaseModel):
    name: str = Field(pattern=r"^[\w.-]{1,80}$")
    messages: list[Message] = Field(min_length=1)


class VersionIn(BaseModel):
    messages: list[Message] = Field(min_length=1)


class PromoteIn(BaseModel):
    version: int


async def _prompt(name):
    row = await app.state.pool.fetchrow("SELECT * FROM prompts WHERE name=$1", name)
    if not row:
        raise HTTPException(404, "no such prompt")
    return row


async def _add_version(conn, prompt_id, messages):
    await conn.execute("SELECT 1 FROM prompts WHERE id=$1 FOR UPDATE", prompt_id)
    return await conn.fetchval(
        "INSERT INTO prompt_versions (prompt_id, version, messages) VALUES "
        "($1, (SELECT COALESCE(MAX(version),0)+1 FROM prompt_versions WHERE prompt_id=$1), $2) RETURNING version",
        prompt_id, [m.model_dump() for m in messages])


@app.post("/admin/prompts", dependencies=[Depends(require_super)])
async def create_prompt(body: PromptIn):
    async with app.state.pool.acquire() as conn, conn.transaction():
        prompt_id = await conn.fetchval(
            "INSERT INTO prompts (name) VALUES ($1) ON CONFLICT (name) DO NOTHING RETURNING id", body.name)
        if not prompt_id:
            raise HTTPException(409, "prompt already exists; add a version instead")
        version = await _add_version(conn, prompt_id, body.messages)
    return {"name": body.name, "version": version, "production_version": 1}


@app.post("/admin/prompts/{name}/versions", dependencies=[Depends(require_super)])
async def add_version(name: str, body: VersionIn):
    prompt = await _prompt(name)
    async with app.state.pool.acquire() as conn, conn.transaction():
        return {"name": name, "version": await _add_version(conn, prompt["id"], body.messages)}


@app.post("/admin/prompts/{name}/promote", dependencies=[Depends(require_super)])
async def promote(name: str, body: PromoteIn):
    prompt = await _prompt(name)
    if not await app.state.pool.fetchval(
            "SELECT 1 FROM prompt_versions WHERE prompt_id=$1 AND version=$2", prompt["id"], body.version):
        raise HTTPException(404, "no such version")
    await app.state.pool.execute("UPDATE prompts SET production_version=$2 WHERE id=$1", prompt["id"], body.version)
    return {"name": name, "production_version": body.version}


@app.get("/admin/prompts/{name}", dependencies=[Depends(require_super)])
async def get_prompt(name: str):
    prompt = await _prompt(name)
    rows = await app.state.pool.fetch(
        "SELECT version, messages FROM prompt_versions WHERE prompt_id=$1 ORDER BY version", prompt["id"])
    return {"name": name, "production_version": prompt["production_version"], "versions": [dict(r) for r in rows]}


@app.get("/admin/prompts", dependencies=[Depends(require_super)])
async def list_prompts():
    names = await app.state.pool.fetch("SELECT name FROM prompts ORDER BY name")
    return [await get_prompt(r["name"]) for r in names]


class Case(BaseModel):
    variables: dict = {}
    input: str = ""
    expected: str = ""
    match: Literal["contains", "exact", "json_schema"] = "contains"
    schema_: dict | None = Field(None, alias="schema")


class DatasetIn(BaseModel):
    name: str
    cases: list[Case] = Field(min_length=1, max_length=200)


class EvalIn(BaseModel):
    dataset_id: int
    prompt_name: str
    versions: list[int] = Field(min_length=1)
    models: list[str] = Field(min_length=1)


@app.post("/admin/datasets", dependencies=[Depends(require_super)])
async def create_dataset(body: DatasetIn):
    for case in body.cases:
        if case.match == "json_schema" and case.schema_:  # an unusable schema would fail every run of the dataset
            reason = guardrails.validate_json("{}", case.schema_)[1]
            if reason and reason.startswith("invalid schema"):
                raise HTTPException(400, reason)
    cases = [c.model_dump(by_alias=True) for c in body.cases]
    dataset_id = await app.state.pool.fetchval(
        "INSERT INTO datasets (name, cases) VALUES ($1,$2) RETURNING id", body.name, cases)
    return {"id": dataset_id}


@app.get("/admin/datasets", dependencies=[Depends(require_super)])
async def list_datasets():
    rows = await app.state.pool.fetch("SELECT id, name, jsonb_array_length(cases) cases FROM datasets ORDER BY id")
    return [dict(r) for r in rows]


@app.post("/admin/evals", dependencies=[Depends(require_super)])
async def create_eval(body: EvalIn):
    cases = await app.state.pool.fetchval("SELECT cases FROM datasets WHERE id=$1", body.dataset_id)
    if cases is None:
        raise HTTPException(404, "no such dataset")
    prompt = await get_prompt(body.prompt_name)
    versions = {v["version"]: v["messages"] for v in prompt["versions"]}
    if any(v not in versions for v in body.versions):
        raise HTTPException(400, "unknown prompt version")
    _check({"allowed_models": body.models})
    missing = [m for m in body.models if not _available(m)]
    if missing:
        raise HTTPException(400, f"no API key configured for the provider of: {', '.join(missing)}")
    snapshot = {"cases": cases, "messages": {str(v): versions[v] for v in body.versions},
                "prices_usd_per_m": {m: [config.MODELS[m].in_usd, config.MODELS[m].out_usd] for m in body.models}}
    run_id = await app.state.pool.fetchval(
        "INSERT INTO eval_runs (dataset_id, prompt_name, versions, models, snapshot) VALUES ($1,$2,$3,$4,$5) RETURNING id",
        body.dataset_id, body.prompt_name, body.versions, body.models, snapshot)
    return {"id": run_id, "status": "queued"}


def _run(row):
    keys = ("id", "dataset_id", "prompt_name", "versions", "models", "status", "summary", "error")
    return {k: row[k] for k in keys}


@app.get("/admin/evals", dependencies=[Depends(require_super)])
async def list_evals():
    return [_run(r) for r in await app.state.pool.fetch("SELECT * FROM eval_runs ORDER BY id DESC LIMIT 50")]


@app.get("/admin/evals/{run_id}", dependencies=[Depends(require_super)])
async def get_eval(run_id: int):
    row = await app.state.pool.fetchrow("SELECT * FROM eval_runs WHERE id=$1", run_id)
    if not row:
        raise HTTPException(404, "no such run")
    results = await app.state.pool.fetch(
        "SELECT case_index, version, model, passed, schema_valid, latency_ms, cost_inr::float8 cost_inr, output, error "
        "FROM eval_results WHERE run_id=$1 ORDER BY version, model, case_index", run_id)
    # the snapshot is what was submitted (cases, prompt messages, prices), so a run can be checked and repeated
    return {**_run(row), "snapshot": row["snapshot"], "results": [dict(r) for r in results]}


@app.get("/admin/traces")
async def traces(team_id: int | None = None, request_id: str | None = None, correlation_id: str | None = None,
                 limit: int = 50, who=Depends(caller)):
    if who is not None:
        own(who, team_id if team_id is not None else who)
        team_id = who
    correlation_id = guardrails.safe_id(correlation_id) if correlation_id else None  # stored the same way
    return await queries.traces(app.state.pool, team_id, request_id, correlation_id, limit)


@app.get("/admin/stats", dependencies=[Depends(require_super)])
async def stats(hours: int = Query(24, ge=1, le=8760)):
    return await queries.stats(app.state.pool, hours)


@app.get("/admin/shadow/report", dependencies=[Depends(require_super)])
async def shadow_report():
    pool = app.state.pool
    summary = await pool.fetch(
        "SELECT primary_model, shadow_model, COUNT(*) samples, COUNT(error) errors, AVG(similarity) avg_similarity, "
        "AVG(primary_latency_ms) primary_latency_ms, AVG(shadow_latency_ms) shadow_latency_ms, "
        "SUM(primary_cost_inr)::float8 primary_cost_inr, SUM(shadow_cost_inr)::float8 shadow_cost_inr "
        "FROM shadow_results WHERE scored_by='meaning' GROUP BY 1,2")
    samples = await pool.fetch(
        "SELECT request_id, primary_model, shadow_model, primary_output, shadow_output, similarity, error "
        "FROM shadow_results WHERE scored_by='meaning' ORDER BY id DESC LIMIT 20")
    return {"summary": [dict(r) for r in summary], "samples": [dict(r) for r in samples]}


@app.get("/healthz")
async def healthz():
    await app.state.pool.fetchval("SELECT 1")
    return {"ok": True}


WEB = Path(__file__).parent.parent / "web"
app.mount("/static", StaticFiles(directory=WEB), name="static")  # public: UI code and vendored JS only


@app.get("/")
async def ui():
    return FileResponse(WEB / "index.html")


@app.middleware("http")
async def guard_mcp(request: Request, call_next):
    if config.WAKE_URLS and request.url.path.startswith(("/api/", "/admin/")):  # someone is here: wake the workers
        poke(config.WAKE_URLS)
    if request.url.path.startswith("/mcp") and not _is_super(_token(request)):
        return errors.response(401, "super admin only")
    # Serve "/mcp" itself: the mount would redirect to "/mcp/", over http behind a TLS proxy, and clients then
    # drop the Authorization header.
    if request.url.path == "/mcp":
        request.scope["path"] = "/mcp/"
    return await call_next(request)


app.mount("/mcp", _mcp_app)
