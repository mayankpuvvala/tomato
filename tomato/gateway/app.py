"""Gateway data plane. Hot path: auth -> rate limit -> prompt -> blocked topics -> redact -> budget -> cache ->
route -> provider -> settle -> respond. Traces and shadow jobs leave through a non-blocking queue."""
import asyncio
import contextlib
import json
import logging
import random
import secrets
import sys
import time
import uuid
from contextlib import asynccontextmanager

import httpx
import asyncpg
import redis.asyncio as redis_async
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from .. import cache, config, db, errors, guardrails, logs, prompts, routing, tracing, upstream
from ..bodylimit import BodyLimit
from ..idle import Idle, Touch
from ..limits import Limits
from ..schemas import TraceEvent

logs.setup("gateway")
log = logging.getLogger("tomato.gateway")
request_log = logging.getLogger("tomato.request")  # one JSON line per request: ids, status, timing; no content
if not request_log.handlers:
    request_log.addHandler(logging.StreamHandler(sys.stdout))
    request_log.setLevel(logging.INFO)
    request_log.propagate = False
_background = set()
MAX_BODY_BYTES = int(config.env("MAX_BODY_BYTES", str(1_000_000)))
MAX_OUTPUT_TOKENS = int(config.env("MAX_OUTPUT_TOKENS", "4096"))
MAX_CHOICES = 4
NO_RETRY = {"x-should-retry": "false"}


class GatewayError(Exception):
    def __init__(self, status, type_, message, code=None, headers=None):
        super().__init__(message)
        self.status, self.type, self.message = status, type_, message
        self.code, self.headers = code or type_, headers or {}

    def body(self):
        return {"error": {"message": self.message, "type": self.type, "code": self.code}}


def spawn(coro):
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


async def _no_reset(conn):
    pass


async def warm_up(s):
    with contextlib.suppress(Exception):  # Redis down at start-up is handled per request
        await asyncio.gather(*(s.redis.ping() for _ in range(int(config.env("REDIS_POOL_MIN", "8")))))


async def reconnect(s):
    """After a quiet spell the pools are empty: fill them before a burst has to."""
    await asyncio.gather(warm_up(s), *(s.pool.fetchval("SELECT 1")
                                       for _ in range(int(config.env("DB_POOL_MIN", "2")))))


async def go_quiet(s):
    for client in {s.redis, s.trace_redis}:
        await client.connection_pool.disconnect(inuse_connections=False)


@asynccontextmanager
async def lifespan(app):
    s = app.state
    # The gateway sets no session state, so returning a connection needs no extra RESET round trip
    # (asyncpg still rolls back an open transaction before this runs).
    # Connections are opened up front: opening one during a burst adds its handshake to requests' latency.
    size = int(config.env("DB_POOL", "20"))
    s.pool = await db.connect(size=size, min_size=min(size, int(config.env("DB_POOL_MIN", "2"))), reset=_no_reset)
    s.providers = config.providers()  # the environment is fixed for the life of the process
    # A blocking pool queues under load instead of failing with "Too many connections".
    s.redis = redis_async.Redis(connection_pool=redis_async.BlockingConnectionPool.from_url(
        config.REDIS_URL, decode_responses=True, max_connections=int(config.env("REDIS_POOL", "200")), timeout=5))
    s.limits = Limits(s.redis, s.pool)
    s.client = httpx.AsyncClient(limits=httpx.Limits(max_connections=500, max_keepalive_connections=100))
    s.trace_redis = s.redis
    if config.TRACE_REDIS_URL != config.REDIS_URL:  # an outage of the queue must not reach limits and budgets
        s.trace_redis = redis_async.Redis.from_url(config.TRACE_REDIS_URL, decode_responses=True,
                                                   socket_timeout=2, socket_connect_timeout=2)
    s.publisher = tracing.Publisher(s.trace_redis)
    s.publisher.start()
    s.auth_cache, s.auth_loading = {}, {}
    await warm_up(s)
    s.metrics = {"requests": 0, "errors": 0, "cache_hits": 0, "cache_lookups": 0, "fallbacks": 0, "too_large": 0}
    watcher = asyncio.create_task(idle.watch(lambda: go_quiet(s))) if idle.after_s else None
    yield
    if watcher:
        watcher.cancel()
    await s.publisher.stop()
    await s.client.aclose()
    await s.redis.aclose()
    if s.trace_redis is not s.redis:
        await s.trace_redis.aclose()
    await s.pool.close()


app = FastAPI(title="Tomato AI Gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
idle = Idle(config.IDLE_SLEEP_S)


async def body_too_large(scope):
    """Oversized requests are refused before the app sees them; count them and trace the chat ones."""
    s, request = app.state, Request(scope)
    s.metrics["too_large"] += 1
    if request.url.path != "/v1/chat/completions":
        return {}
    ctx = Context(s, request)
    with contextlib.suppress(Exception):  # name the team when the key is good; the answer is 413 either way
        ctx.key, ctx.team = await authenticate(s, request)
    ctx.finish(413, "invalid_request_error")
    return {"x-request-id": ctx.id}


app.add_middleware(BodyLimit, limit=MAX_BODY_BYTES, on_reject=body_too_large)
if idle.after_s:
    app.add_middleware(Touch, idle=idle, on_wake=lambda: reconnect(app.state))
errors.install(app)


@app.exception_handler(GatewayError)
async def _gateway_error(_, exc):
    return JSONResponse(exc.body(), exc.status, exc.headers)


async def load_identity(s, digest):
    """One query for the key and its team. The result expires AUTH_CACHE_S after the query was sent."""
    sent = time.monotonic()
    row = await s.pool.fetchrow(
        "SELECT t.*, k.id AS key_id, k.rpm AS key_rpm FROM api_keys k JOIN teams t ON t.id=k.team_id "
        "WHERE k.key_hash=$1 AND NOT k.revoked", digest)
    if not row:
        s.auth_cache.pop(digest, None)
        return None
    team = dict(row)
    key = {"id": team.pop("key_id"), "team_id": team["id"], "rpm": team.pop("key_rpm")}
    s.auth_cache[digest] = (sent + config.AUTH_CACHE_S, key, team)
    return key, team


def shared_load(s, digest):
    """One lookup per key at a time, however many requests are waiting for it."""
    task = s.auth_loading.get(digest)
    if not task:
        task = s.auth_loading[digest] = asyncio.create_task(load_identity(s, digest))

        def done(finished):
            s.auth_loading.pop(digest, None)
            if not finished.cancelled() and finished.exception():
                log.warning("key lookup failed: %s", type(finished.exception()).__name__)

        task.add_done_callback(done)
    return task


async def authenticate(s, request):
    header = request.headers.get("authorization", "")
    key = header[7:].strip() if header.lower().startswith("bearer ") else ""
    digest = db.hash_key(key)
    hit = s.auth_cache.get(digest)
    remaining = hit[0] - time.monotonic() if hit else 0
    if remaining > 0:
        # A key in use is re-read in the background, so requests do not wait for the database. An entry is
        # still never served after it expires: revocation takes effect within AUTH_CACHE_S, as before.
        if remaining < config.AUTH_CACHE_S / 2:
            shared_load(s, digest)
        return hit[1], hit[2]
    found = None
    if key:
        lookup = asyncio.shield(shared_load(s, digest)) if config.AUTH_CACHE_S > 0 else load_identity(s, digest)
        found = await lookup
    if not found:
        raise GatewayError(401, "invalid_api_key", "Incorrect API key provided")
    return found


def tool_steps(messages, calls):
    """(tools the model asked for in this answer, results handed back to it in this request), redacted and cut."""
    asked = [{"name": guardrails.redact(str(c["function"].get("name")))[0][:100],
              "arguments": str(guardrails.redact_value({"arguments": c["function"].get("arguments") or ""})[0]["arguments"])[:300]}
             for c in calls]
    first = len(messages)
    while first and messages[first - 1].get("role") == "tool":
        first -= 1
    names = {c.get("id"): c["function"].get("name") for m in messages[:first] for c in m.get("tool_calls") or []}
    returned = [{"name": names.get(m.get("tool_call_id")),
                 "result": guardrails.redact(guardrails.text_of(m.get("content")))[0][:300]} for m in messages[first:]]
    return asked, returned


class Context:
    """Everything known about one request; becomes its trace."""

    def __init__(self, s, request):
        self.s = s
        self.id = "req_" + uuid.uuid4().hex
        self.started = time.perf_counter()
        self.provider_s = 0.0
        self.team = self.key = self.model = None
        self.messages, self.attempts = [], []
        self.cached_from = None
        self.cache_state = "bypass"
        self.fallback = False
        self.prompt_name = self.prompt_version = None
        self.route = guardrails.safe_id(request.headers.get("x-tomato-route", "default"), generated_ok=False)
        self.correlation = guardrails.safe_id(request.headers.get("x-correlation-id", "")) or self.id
        self.stream = False
        self.ttft_ms = None
        self.prompt_tokens = self.completion_tokens = self.cost = 0
        self.output = ""
        self.tool_calls = []
        self.variant = None
        self.done = False

    def elapsed_ms(self):
        return (time.perf_counter() - self.started) * 1000

    def overhead_ms(self):
        return max(0.0, self.elapsed_ms() - self.provider_s * 1000)

    async def timed(self, awaitable):
        """Time spent waiting on providers (or backoff) is not gateway overhead."""
        start = time.perf_counter()
        try:
            return await awaitable
        finally:
            self.provider_s += time.perf_counter() - start

    def headers(self):
        out = {"x-request-id": self.id, "x-tomato-cache": self.cache_state,
               "x-tomato-fallback": str(self.fallback).lower(), "x-tomato-overhead-ms": f"{self.overhead_ms():.1f}"}
        if self.model:
            out["x-tomato-provider"], out["x-tomato-model"] = self.model.provider, self.model.name
        elif self.cached_from:
            out["x-tomato-provider"], out["x-tomato-model"] = self.cached_from.provider, self.cached_from.name
        return out

    def finish(self, status=200, error_type=None):
        """Publish the trace exactly once. Previews are built from redacted text only."""
        if self.done:
            return
        self.done = True
        m = self.s.metrics
        m["requests"] += 1
        m["errors"] += status >= 500
        m["fallbacks"] += self.fallback
        served = self.model or self.cached_from  # a cache hit is answered by the model that wrote the entry
        if config.REQUEST_LOG:
            request_log.info(json.dumps({
                "ts": round(time.time(), 3), "request_id": self.id, "correlation_id": self.correlation,
                "team_id": self.team and self.team["id"], "key_id": self.key and self.key["id"], "route": self.route,
                "status": status, "error_type": error_type, "latency_ms": round(self.elapsed_ms(), 1),
                "overhead_ms": round(self.overhead_ms(), 1), "provider": served and served.provider,
                "model": served and served.name, "cache": self.cache_state, "fallback": self.fallback,
                "stream": self.stream}))
        preview = " | ".join(guardrails.redact(guardrails.text_of(x.get("content")))[0]
                             for x in self.messages if x.get("role") in ("user", "tool"))
        output = guardrails.redact(self.output)[0]
        asked, returned = tool_steps(self.messages, self.tool_calls)
        self.s.publisher.publish(TraceEvent(**{
            "tool_calls": asked, "tool_results": returned,
            "request_id": self.id, "correlation_id": self.correlation,
            "team_id": self.team and self.team["id"], "route": self.route,
            "policy": self.team and self.team["routes"].get(self.route, self.team["routing_policy"]),
            "provider": served and served.provider, "model": served and served.name,
            "prompt_name": self.prompt_name, "prompt_version": self.prompt_version,
            "prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
            "cost_inr": self.cost / 1_000_000, "latency_ms": round(self.elapsed_ms(), 1),
            "ttft_ms": self.ttft_ms, "overhead_ms": round(self.overhead_ms(), 1),
            "cache_hit": self.cache_state == "hit", "cache": self.cache_state, "fallback": self.fallback, "attempts": self.attempts,
            "status": status, "error_type": error_type, "stream": self.stream, "variant": self.variant,
            "input_preview": preview[:500], "output_preview": output[:500], "created_at": time.time()}))

    async def ledger(self, model, prompt_tokens, completion_tokens, kind, reservation, estimated):
        """Write the durable ledger row and settle the reservation. Returns the cost in micro-INR."""
        cost = model.cost_micro_inr(prompt_tokens, completion_tokens)
        await self.s.pool.execute(
            "INSERT INTO usage_ledger (request_id, team_id, key_id, provider, model, kind, prompt_tokens, "
            "completion_tokens, cost_micro_inr, estimated) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
            self.id, self.team["id"], self.key["id"], model.provider, model.name, kind,
            prompt_tokens, completion_tokens, cost, estimated)
        self.cost += cost
        await self.s.limits.settle(self.team, reservation, cost, prompt_tokens + completion_tokens)
        return cost

    async def record(self, model, usage, estimated, kind="chat", reservation=None):
        """Bill a call that produced the client's answer, with its actual usage."""
        prompt_tokens, completion_tokens = usage
        self.prompt_tokens += prompt_tokens  # counted first: the client is told them even if settling fails
        self.completion_tokens += completion_tokens
        await self.ledger(model, prompt_tokens, completion_tokens, kind, reservation, estimated)

    async def record_timeout(self, model, prompt_tokens, completion_tokens, kind, reservation):
        """The provider may still charge for an attempt we gave up on, so the reserved estimate is billed.
        It is not added to the token counts returned to the client, which describe the answer it got."""
        await self.ledger(model, prompt_tokens, completion_tokens, kind, reservation, True)


async def hold_embedding(ctx, query):
    """Holds the budget for one embedding before it is bought. Returns the reservation id, or None when the team
    cannot afford it (the request then skips the cache)."""
    reservation = f"{ctx.id}:embed"
    estimate = int((len(query.encode()) // 2 + 8) * config.EMBEDDING_USD_PER_M * config.USD_INR) + 1
    return None if await ctx.s.limits.reserve(ctx.team, reservation, estimate, 0) else reservation


async def bill_embedding(ctx, tokens, reservation):
    """Embedding spend counts against the INR budget; its tokens are kept out of chat token totals."""
    cost = int(tokens * config.EMBEDDING_USD_PER_M * config.USD_INR)
    await ctx.s.pool.execute(
        "INSERT INTO usage_ledger (request_id, team_id, key_id, provider, model, kind, prompt_tokens, "
        "completion_tokens, cost_micro_inr) VALUES ($1,$2,$3,$4,$5,'embedding',$6,0,$7)",
        ctx.id, ctx.team["id"], ctx.key["id"], config.EMBEDDING_PROVIDER, config.EMBEDDING_MODEL, tokens, cost)
    await ctx.s.limits.settle(ctx.team, reservation, cost, 0)
    ctx.cost += cost


async def same_answer(ctx, query, stored, chaos):
    """Asks the cheapest usable model whether a stored question's answer also answers this one. Fails closed:
    no budget, a timeout, an error or anything but "yes" is a miss. Billed to the team like any call."""
    s = ctx.s
    usable = routing.order("cheapest", None, ctx.team["allowed_models"], set(s.providers) - chaos, {}, {}, 200)
    model = usable and usable[0]
    if not model or await s.limits.breaker_state(model.provider) != "closed":
        return False
    messages = cache.verify_messages(query, stored)
    estimate, limit = estimate_tokens(messages, None), config.CACHE_VERIFY_TIMEOUT_S
    reservation, out_tokens = f"{ctx.id}:verify", 128  # room for a reasoning model to think before "yes"
    if await s.limits.reserve(ctx.team, reservation, model.cost_micro_inr(estimate, out_tokens), estimate + out_tokens):
        return False
    payload = upstream.shape_body(model, {"messages": messages, "temperature": 0}, False, out_tokens)
    try:
        data = await ctx.timed(asyncio.wait_for(
            upstream.complete(s.client, s.providers[model.provider], payload, limit), limit))
    except Exception as exc:
        log.warning("cache verification failed: %s", type(exc).__name__)
        if isinstance(exc, asyncio.TimeoutError) or getattr(exc, "billable", False):
            await ctx.record_timeout(model, estimate, out_tokens, "verify", reservation)
        else:
            await s.limits.settle(ctx.team, reservation, 0, 0)
        return False
    answer = str(data["choices"][0]["message"].get("content") or "")
    usage = usage_of(data) or (estimate, len(answer) // 4)
    await ctx.ledger(model, *usage, "verify", reservation, usage_of(data) is None)
    return answer.strip().lower() == "yes"


def scrub(value):
    """Postgres and JSON consumers reject NUL and lone surrogates."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {scrub(k): scrub(v) for k, v in value.items()}
    return value


def check_body(body):
    def need(ok, field):
        if not ok:
            raise GatewayError(400, "invalid_request_error", f"Invalid value for '{field}'")

    def number(v, low, high, kind=(int, float)):
        return isinstance(v, kind) and not isinstance(v, bool) and low <= v <= high

    for field, low, high, kind in (("max_tokens", 1, 100_000, int), ("max_completion_tokens", 1, 100_000, int),
                                   ("n", 1, 8, int), ("temperature", 0, 2, (int, float)), ("top_p", 0, 1, (int, float))):
        need(body.get(field) is None or number(body[field], low, high, kind), field)
    for field in ("functions", "function_call", "logprobs", "top_logprobs", "logit_bias"):
        # empty values ask for nothing, and some clients always send them
        if body.get(field) not in (None, False, {}, []) and (field, body.get(field)) != ("function_call", "none"):
            hint = " Use 'tools' and 'tool_choice'." if field.startswith("function") else ""
            raise GatewayError(400, "invalid_request_error", f"'{field}' is not supported.{hint}",
                               code="unsupported_parameter")
    need(body.get("model") is None or isinstance(body["model"], str), "model")
    need(body.get("stream") is None or isinstance(body["stream"], bool), "stream")
    for field in ("stream_options", "response_format", "prompt"):
        need(body.get(field) is None or isinstance(body[field], dict), field)
    need(body.get("tools") is None or (isinstance(body["tools"], list)
         and all(isinstance(t, dict) for t in body["tools"])), "tools")
    stop = body.get("stop")
    need(stop is None or isinstance(stop, str) or (isinstance(stop, list) and all(isinstance(x, str) for x in stop)), "stop")
    ref = body.get("prompt")
    if ref is not None:
        need(isinstance(ref.get("name"), str), "prompt.name")
        need(ref.get("version") is None or number(ref["version"], 1, 1_000_000, int), "prompt.version")
        need(ref.get("variables") is None or isinstance(ref["variables"], dict), "prompt.variables")
    fmt = (body.get("response_format") or {}).get("json_schema")
    need(fmt is None or isinstance(fmt, dict), "response_format.json_schema")
    need(fmt is None or fmt.get("schema") is None or isinstance(fmt["schema"], dict), "response_format.json_schema.schema")
    for message in body.get("messages") if isinstance(body.get("messages"), list) else []:
        if isinstance(message, dict) and (message.get("role") == "function" or message.get("function_call")):
            raise GatewayError(400, "invalid_request_error", "'function' messages are not supported. Use 'tool'.",
                               code="unsupported_parameter")
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        need(calls is None or (isinstance(calls, list) and all(
            isinstance(c, dict) and isinstance(c.get("function"), dict) for c in calls)), "messages.tool_calls")
        content = message.get("content") if isinstance(message, dict) else None
        need(content is None or isinstance(content, str) or (isinstance(content, list) and all(
            isinstance(p, dict) and isinstance(p.get("text", ""), str) for p in content)), "messages.content")


def clean_messages(messages):
    if not isinstance(messages, list) or not all(isinstance(m, dict) and m.get("role") for m in messages):
        raise GatewayError(400, "invalid_request_error", "'messages' must be a list of {role, content} objects")
    keep = ("role", "content", "name", "tool_calls", "tool_call_id")
    return [{k: m[k] for k in keep if k in m} for m in messages]


def estimate_tokens(messages, tools):
    return len(json.dumps([messages, tools or []], default=str)) // 3 + 8


def chaos_set(request):
    if not config.ENABLE_EVAL_HOOKS:
        return set()
    name, _, value = request.headers.get("x-tomato-chaos", "").partition("=")
    return {v.strip() for v in value.split(",") if v.strip()} if name.strip() == "fail-provider" else set()


async def call_with_fallback(ctx, candidates, body, chaos, stream, max_tokens, kind="chat"):
    """Returns (model, result, reservation_id, estimated_prompt_tokens). Only returns once a provider has
    answered (for streams: sent its first chunk), so switching providers here is invisible to the client."""
    s, deadline = ctx.s, time.monotonic() + config.REQUEST_DEADLINE_S
    providers = s.providers
    estimate = estimate_tokens(body["messages"], body.get("tools"))
    skipped, last_error, attempted = [], None, False

    async def one_provider(model, attempts, reserved=False):
        """reserved: the first attempt's budget (at max_tokens) is already held."""
        nonlocal last_error, attempted
        for number in range(attempts):
            remaining = deadline - time.monotonic()
            reservation = f"{ctx.id}:{len(ctx.attempts)}"
            held = reserved and number == 0
            if remaining <= 0:
                if held:
                    await s.limits.settle(ctx.team, reservation, 0, 0)
                return None
            explicit = body.get("max_tokens") or body.get("max_completion_tokens")
            caps = [max_tokens] if explicit else [max_tokens, *(c for c in (256, 128) if c < max_tokens)]
            if held:
                cap, out_tokens, short = max_tokens, max_tokens * (body.get("n") or 1), None
                caps = []
            for cap_ in caps:
                cap = cap_
                out_tokens = cap * (body.get("n") or 1)
                short = await s.limits.reserve(ctx.team, reservation, model.cost_micro_inr(estimate, out_tokens),
                                               estimate + out_tokens)
                if not short:
                    break
            if short:
                await s.limits.breaker_release_probe(model.provider)
                raise GatewayError(429, "budget_exceeded", f"Team budget exceeded ({short} budget)", headers=NO_RETRY)
            call = upstream.open_stream if stream else upstream.complete
            began, attempted = time.perf_counter(), True
            try:
                payload = upstream.shape_body(model, body, stream, cap)
                limit = min(config.UPSTREAM_TIMEOUT_S, remaining)
                try:  # httpx timeouts are per read; this caps the whole attempt
                    result = await ctx.timed(asyncio.wait_for(
                        call(s.client, providers[model.provider], payload, limit), limit))
                except asyncio.TimeoutError:
                    raise upstream.UpstreamError(408, "upstream timeout", billable=True)
            except upstream.UpstreamError as exc:
                if exc.billable:
                    await ctx.record_timeout(model, estimate, out_tokens, kind, reservation)
                else:
                    await s.limits.settle(ctx.team, reservation, 0, 0)
                last_error = exc
                ctx.attempts.append({"provider": model.provider, "model": model.name, "status": exc.status,
                                     "error": guardrails.redact(exc.message)[0][:200],
                                     "ms": round((time.perf_counter() - began) * 1000, 1)})
                if exc.status in (400, 413, 422):  # the request, not the provider, is the likely problem
                    await s.limits.breaker_release_probe(model.provider)
                    return None
                state = await s.limits.breaker_record(model.provider, False)
                delay = exc.retry_after or config.BACKOFF_BASE_S * 2 ** number * (1 + random.random())
                # A hung provider would eat the deadline if retried, so a timeout moves straight on.
                if (exc.status == 408 or not exc.retryable or state == "open" or number + 1 >= attempts or delay > 2
                        or time.monotonic() + delay >= deadline):
                    return None
                await ctx.timed(asyncio.sleep(delay))
                continue
            except BaseException:
                await s.limits.breaker_release_probe(model.provider)
                await s.limits.settle(ctx.team, reservation, 0, 0)
                raise
            took = round((time.perf_counter() - began) * 1000, 1)
            ctx.attempts.append({"provider": model.provider, "model": model.name, "status": 200, "error": None, "ms": took})
            ctx.model = model
            ctx.fallback = any(a["status"] != 200 and a["model"] != model.name for a in ctx.attempts) or bool(skipped)
            if not stream:  # a stream is judged when it ends
                await s.limits.breaker_record(model.provider, True)
            spawn(routing.record_latency(s.redis, model.name, took))
            return model, result, reservation, estimate
        return None

    for model in candidates:
        if model.provider in chaos:
            # Simulated failure for this request only: the shared breaker is not touched.
            ctx.attempts.append({"provider": model.provider, "model": model.name, "status": 503,
                                 "error": "chaos: provider failing", "ms": 0})
            continue
        out = max_tokens * (body.get("n") or 1)
        state, short = await s.limits.allow_and_reserve(model.provider, ctx.team, f"{ctx.id}:{len(ctx.attempts)}",
                                                        model.cost_micro_inr(estimate, out), estimate + out)
        if state == "open":
            skipped.append(model)
            ctx.attempts.append({"provider": model.provider, "model": model.name, "status": 0,
                                 "error": "circuit open", "ms": 0})
            continue
        outcome = await one_provider(model, 1 if state == "probe" else config.MAX_ATTEMPTS_PER_PROVIDER, not short)
        if outcome:
            return outcome
    # Nothing else worked: one try for each model behind an open breaker beats a certain failure. A quota is per
    # model and the breaker per provider, so another model of that provider may well answer.
    for model in skipped:
        outcome = await one_provider(model, 1)
        if outcome:
            return outcome
    if last_error and last_error.status in (400, 413, 422):
        raise GatewayError(400, "invalid_request_error", guardrails.redact(last_error.message)[0])
    failed = [a["status"] for a in ctx.attempts if a["status"] not in (0, 200) and not str(a["error"]).startswith("chaos")]
    if last_error and failed and all(status == 429 for status in failed):
        raise GatewayError(429, "rate_limit_exceeded", "Every provider is rate limited; try again shortly",
                           headers={"Retry-After": str(max(1, int(last_error.retry_after or 5)))})
    raise GatewayError(502, "upstream_error", "All providers failed for this request")


def usage_of(data):
    usage = data.get("usage") or {}
    if usage.get("prompt_tokens") is None:
        return None
    return usage["prompt_tokens"], usage.get("completion_tokens") or 0


def usage_dict(prompt_tokens, completion_tokens):
    return {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens}


def normalise_tool_calls(calls, ids, with_index):
    """Some providers omit ids or delta indexes, which OpenAI SDKs require. A delta that names a function
    starts a new call; one without a name continues the previous call."""
    for call in calls or []:
        if not call.get("id"):
            call.pop("id", None)
        named = bool((call.get("function") or {}).get("name"))
        if with_index:
            if "index" not in call:
                call["index"] = len(ids) if named else max(ids, default=0)
            if named:
                call["id"] = ids[call["index"]] = call.get("id") or ids.get(call["index"]) or "call_" + uuid.uuid4().hex[:24]
                call.setdefault("type", "function")
        else:
            call["id"] = call.get("id") or "call_" + uuid.uuid4().hex[:24]
            call.setdefault("type", "function")


def finish_reason(reason, has_tool_calls):
    """Some providers report "stop" for an answer that calls tools; agents branch on "tool_calls"."""
    return "tool_calls" if has_tool_calls and reason in (None, "stop") else reason or "stop"


def completion(ctx, model_name, choices, usage):
    return {"id": "chatcmpl-" + ctx.id[4:], "object": "chat.completion", "created": int(time.time()),
            "model": model_name, "choices": choices, "usage": usage}


def sse(data):
    return f"data: {json.dumps(data)}\n\n"


def replay_as_stream(ctx, data, include_usage):
    """Turn a finished completion (cache hit or validated JSON) into SSE chunks."""
    base = {"id": data["id"], "object": "chat.completion.chunk", "created": data["created"], "model": data["model"]}

    async def events():
        for choice in data["choices"]:
            message, index = choice["message"], choice.get("index", 0)
            delta = {"role": "assistant", "content": message.get("content")}
            if message.get("tool_calls"):
                delta["tool_calls"] = [{**c, "index": i} for i, c in enumerate(message["tool_calls"])]
            yield sse({**base, "choices": [{"index": index, "delta": delta, "finish_reason": None}]})
            yield sse({**base, "choices": [{"index": index, "delta": {}, "finish_reason": choice.get("finish_reason")}]})
        if include_usage:
            yield sse({**base, "choices": [], "usage": data["usage"]})
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers=ctx.headers())


def assistant_message(raw):
    out = {"role": "assistant", "content": raw.get("content")}
    if raw.get("tool_calls"):
        out["tool_calls"] = raw["tool_calls"]
        normalise_tool_calls(out["tool_calls"], {}, with_index=False)
    return out


@app.post("/v1/chat/completions")
async def chat(request: Request):
    s = app.state
    ctx = Context(s, request)
    try:
        return await handle(ctx, request)
    except GatewayError as exc:
        exc.headers = {**ctx.headers(), **exc.headers}
        ctx.finish(exc.status, exc.type)
        raise
    except redis_async.RedisError as exc:  # fail closed: without Redis neither limits nor budgets can be enforced
        log.error("request %s: redis unavailable (%s)", ctx.id, type(exc).__name__)
        ctx.finish(503, "service_unavailable")
        raise GatewayError(503, "service_unavailable", "Rate limit and budget store is unavailable",
                           headers={"x-request-id": ctx.id, "Retry-After": "5"})
    except Exception:
        log.exception("request %s failed", ctx.id)
        ctx.finish(500, "internal_error")
        raise GatewayError(500, "internal_error", "Internal gateway error", headers={"x-request-id": ctx.id})


async def handle(ctx, request):
    s = ctx.s
    ctx.key, ctx.team = await authenticate(s, request)
    wait, spend = await s.limits.admit(ctx.key["id"], ctx.key["rpm"], ctx.id, ctx.team)
    if wait:
        raise GatewayError(429, "rate_limit_exceeded", f"Rate limit of {ctx.key['rpm']} requests per minute reached",
                           headers={"Retry-After": str(wait)})
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise GatewayError(413, "invalid_request_error", "Request body is too large")
    try:
        body = scrub(json.loads(raw))
        assert isinstance(body, dict)
    except Exception:
        raise GatewayError(400, "invalid_request_error", "Request body must be a JSON object")
    check_body(body)
    fmt = body.get("response_format") or {}
    if fmt.get("type") in ("json_schema", "json_object") and (fmt.get("json_schema") or {}).get("schema"):
        # a schema that cannot be enforced is refused here, before anything is billed
        reason = guardrails.check_schema(fmt["json_schema"]["schema"])
        if reason:
            raise GatewayError(400, "invalid_request_error", f"Unsupported JSON schema: {guardrails.redact(reason)[0]}",
                               code="invalid_schema")
    for field in ("max_tokens", "max_completion_tokens"):
        if body.get(field) is not None:
            body[field] = min(body[field], MAX_OUTPUT_TOKENS)
    if body.get("n") is not None:
        body["n"] = min(body["n"], MAX_CHOICES)
    if fmt.get("type") in ("json_schema", "json_object"):
        body["n"] = None  # only one choice is validated, so only one is asked for
    ctx.stream = bool(body.get("stream"))
    messages = clean_messages(body.get("messages") or [])

    ref = body.get("prompt")
    if ref:
        try:
            version, template = await prompts.load(s.pool, ref["name"], ref.get("version"))
            messages = prompts.render(template, ref.get("variables") or {}) + messages
        except (KeyError, TypeError, prompts.PromptError) as exc:
            raise GatewayError(400, "invalid_request_error", f"prompt: {exc}")
        ctx.prompt_name, ctx.prompt_version = ref["name"], version
    if not messages:
        raise GatewayError(400, "invalid_request_error", "'messages' is empty")

    supplied = [{"role": "user", "content": str(v)} for v in ((ref or {}).get("variables") or {}).values()]
    topic = guardrails.blocked_topic(messages + supplied, ctx.team["blocked_topics"])
    messages, redactions = guardrails.redact_messages(messages)
    ctx.messages = messages
    if topic:
        raise GatewayError(400, "content_blocked", f"This request touches a blocked topic: {topic}")
    short = await s.limits.exhausted(ctx.team, spend)
    if short:
        raise GatewayError(429, "budget_exceeded", f"Team budget exceeded ({short} budget)", headers=NO_RETRY)

    body = {**body, "messages": messages}
    for field in ("tools", "tool_choice", "response_format", "stop"):
        if body.get(field) is not None:
            body[field], n = guardrails.redact_value(body[field])
            redactions += n
    max_tokens = min(body.get("max_completion_tokens") or body.get("max_tokens") or config.DEFAULT_MAX_TOKENS,
                     MAX_OUTPUT_TOKENS)
    include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
    policy = ctx.team["routes"].get(ctx.route, ctx.team["routing_policy"])
    requested = body.get("model") or "auto"
    allowed = ctx.team["allowed_models"]
    if requested in config.MODELS and allowed and requested not in allowed:
        raise GatewayError(400, "invalid_request_error", f"Model {requested} is not allowed for this team",
                           code="model_not_allowed")
    chaos = chaos_set(request)

    # Semantic cache
    query = scope_key = embedding = None
    if ctx.team["cache_enabled"] and request.headers.get("x-tomato-cache", "").lower() != "off":
        query = cache.eligible(body, messages, redactions)
    held = query and config.EMBEDDING_PROVIDER not in chaos and await hold_embedding(ctx, query)
    if held:
        try:
            embedding, embed_tokens = await ctx.timed(upstream.embed(s.client, query, timeout=3.0, providers=s.providers))
        except Exception as exc:
            log.warning("embedding failed, cache bypassed: %s", type(exc).__name__)
        if not embedding:
            await s.limits.settle(ctx.team, held, 0, 0)
        else:
            await bill_embedding(ctx, embed_tokens, held)
            scope_key = cache.scope(ctx.team["id"], [ctx.prompt_name, ctx.prompt_version], policy, ctx.route, body, messages, ctx.team["allowed_models"])
            s.metrics["cache_lookups"] += 1
            hit, candidate = await cache.lookup(s.pool, ctx.team["id"], scope_key, query, embedding,
                                                ctx.team["cache_threshold"])
            if candidate and config.CACHE_VERIFY and await same_answer(ctx, query, candidate[0], chaos):
                hit = candidate[1]
            source = hit and config.MODELS.get(hit["model"])
            if source and source.provider in chaos:  # asked to fail that provider: do not answer with its cached reply
                hit = None
            if hit:
                ctx.cached_from = source
                s.metrics["cache_hits"] += 1
                ctx.cache_state = "hit"
                data = completion(ctx, hit["model"], hit["choices"], usage_dict(0, 0))
                ctx.output = guardrails.text_of(hit["choices"][0]["message"].get("content"))
                ctx.finish()
                return replay_as_stream(ctx, data, include_usage) if ctx.stream else JSONResponse(data, headers=ctx.headers())
            ctx.cache_state = "miss"

    latency, quality = await routing.observed(s.redis, s.pool, policy)
    candidates = routing.order(policy, requested, allowed, set(s.providers), latency, quality,
                               estimate_tokens(messages, body.get("tools")))
    ab = ctx.team["ab"]
    if ab and requested not in config.MODELS:
        ctx.variant = "b" if routing.bucket(ctx.id) < ab.get("pct", 0) else "a"
        if ctx.variant == "b":
            candidates.sort(key=lambda m: m.name != ab.get("model"))
    if request.headers.get("x-tomato-no-fallback", "").lower() == "true":
        # a pinned call (evals, shadow) must never be answered by another model under the requested name
        if requested in config.MODELS and (not candidates or candidates[0].name != requested):
            raise GatewayError(400, "invalid_request_error", f"Model {requested} is not available: "
                               "its provider is not configured", code="model_not_available")
        candidates = candidates[:1]
    if not candidates:
        raise GatewayError(502, "upstream_error", "No provider is configured for this team")

    response_format = body.get("response_format") or {}
    structured = response_format.get("type") in ("json_schema", "json_object")
    if ctx.stream and not structured:
        return await stream_response(ctx, candidates, body, chaos, max_tokens, include_usage,
                                     query, scope_key, embedding)

    send, schema = body, None
    if structured:
        schema = (response_format.get("json_schema") or {}).get("schema")
        instruction = "Reply with only a JSON object, no prose and no code fences."
        if schema:
            instruction += " It must match this JSON Schema: " + json.dumps(schema)
        send = {**body, "messages": [{"role": "system", "content": instruction}, *messages],
                "response_format": None if body.get("tools") else {"type": "json_object"}}
    model, data, reservation, estimate = await call_with_fallback(ctx, candidates, send, chaos, False, max_tokens)
    message = assistant_message(data["choices"][0]["message"])
    usage = usage_of(data)
    await ctx.record(model, usage or (estimate, len(message["content"] or "") // 4), usage is None, reservation=reservation)
    total = [ctx.prompt_tokens, ctx.completion_tokens]

    if structured and not message.get("tool_calls"):
        cleaned, reason = guardrails.validate_json(message["content"], schema)
        if reason:  # exactly one repair attempt
            repair = {**send, "messages": [*send["messages"],
                      {"role": "assistant", "content": guardrails.redact(message["content"] or "")[0]},
                      {"role": "user", "content": f"That output failed validation ({guardrails.redact(reason)[0]}). "
                                                  "Return only the corrected JSON."}]}
            model, data, reservation, estimate = await call_with_fallback(
                ctx, sorted(candidates, key=lambda m: m.name != model.name), repair, chaos, False, max_tokens, "repair")
            message = assistant_message(data["choices"][0]["message"])
            usage = usage_of(data)
            await ctx.record(model, usage or (estimate, len(message["content"] or "") // 4), usage is None,
                             "repair", reservation)
            total = [ctx.prompt_tokens, ctx.completion_tokens]
            cleaned, reason = guardrails.validate_json(message["content"], schema)
            if reason:
                ctx.output = message["content"] or ""
                raise GatewayError(422, "schema_validation_failed",
                                   f"Model output failed schema validation after one repair: {guardrails.redact(reason)[0]}")
        message["content"] = cleaned

    choices = [{"index": 0, "message": message,
                "finish_reason": finish_reason(data["choices"][0].get("finish_reason"), message.get("tool_calls"))}]
    for extra in data["choices"][1:]:
        other = assistant_message(extra["message"])
        choices.append({"index": extra.get("index"), "message": other,
                        "finish_reason": finish_reason(extra.get("finish_reason"), other.get("tool_calls"))})
    out = completion(ctx, model.name, choices, usage_dict(*total))
    ctx.output = message["content"] or json.dumps(message.get("tool_calls") or "")
    ctx.tool_calls = message.get("tool_calls") or []
    if embedding and scope_key:
        await maybe_store(ctx, scope_key, query, embedding, model.name, choices)
    ctx.finish()
    maybe_shadow(ctx, body)
    return replay_as_stream(ctx, out, include_usage) if ctx.stream else JSONResponse(out, headers=ctx.headers())


async def maybe_store(ctx, scope_key, query, embedding, model_name, choices):
    choice = choices[0]
    content = choice["message"].get("content")
    if (choice["finish_reason"] == "stop" and content and not choice["message"].get("tool_calls")
            and not guardrails.redact(cache.without_role_addresses(content))[1]):  # answers with PII are never cached
        await cache.store(ctx.s.pool, ctx.team["id"], scope_key, query, embedding,
                          {"model": model_name, "choices": choices}, ctx.team["cache_ttl_s"])


def maybe_shadow(ctx, body):
    shadow = ctx.team["shadow"]
    if not shadow or random.random() * 100 >= shadow.get("pct", 0) or body.get("tools"):
        return
    ctx.s.publisher.publish({
        "team_id": ctx.team["id"], "request_id": ctx.id, "shadow_model": shadow["model"],
        "primary_model": ctx.model.name, "primary_output": guardrails.redact(ctx.output)[0],
        "primary_latency_ms": ctx.elapsed_ms(), "primary_cost_inr": ctx.cost / 1_000_000,
        "messages": body["messages"]}, tracing.SHADOW_STREAM)


class CleanupStreamingResponse(StreamingResponse):
    def __init__(self, content, cleanup, **kwargs):
        super().__init__(content, **kwargs)
        self.cleanup = cleanup

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            spawn(self.cleanup())


async def stream_response(ctx, candidates, body, chaos, max_tokens, include_usage, query, scope_key, embedding):
    model, stream, reservation, estimate = await call_with_fallback(ctx, candidates, body, chaos, True, max_tokens)
    ctx.ttft_ms = round(ctx.elapsed_ms(), 1)
    text, finish, usage, settled = [], {"reason": None, "tools": False, "tool_chars": 0, "calls": {}}, [None], []

    async def bill(outcome):
        ctx.output = "".join(text)
        ctx.tool_calls = [{"function": f} for f in finish["calls"].values()]
        generated = len(ctx.output) + finish["tool_chars"]
        await ctx.record(model, usage[0] or (estimate, generated // 4), usage[0] is None, reservation=reservation)
        if outcome == "cancelled":
            await ctx.s.limits.breaker_release_probe(model.provider)
        else:
            await ctx.s.limits.breaker_record(model.provider, outcome == "ok")

    def settle(outcome="ok"):
        """Billing runs exactly once, in its own task: client disconnects cannot cancel it half way."""
        if not settled:
            task = asyncio.create_task(bill(outcome))
            _background.add(task)
            task.add_done_callback(_background.discard)
            settled.append(task)
        return asyncio.shield(settled[0])

    async def finish_billing(outcome="ok"):
        """The answer is already with the client: a store that died mid-stream must not cut the stream off."""
        try:
            await settle(outcome)
        except Exception as exc:
            log.error("request %s: billing failed (%s)", ctx.id, type(exc).__name__)

    async def cleanup():
        """Runs after every stream, however it ended (including before the first chunk was read)."""
        try:
            await settle("cancelled")
        except Exception:
            log.exception("billing failed for %s", ctx.id)
        finally:
            ctx.finish(499, "client_cancelled")  # no-op if already traced
            await stream.close()

    async def events():
        ids, base = {}, {}
        try:
            source = stream.chunks().__aiter__()
            while True:
                try:
                    chunk = await ctx.timed(source.__anext__())
                except StopAsyncIteration:
                    break
                found = usage_of(chunk) or usage_of(chunk.get("x_groq") or {})
                if found:
                    usage[0] = found
                base = {"id": "chatcmpl-" + ctx.id[4:], "object": "chat.completion.chunk",
                        "created": chunk.get("created") or int(time.time()), "model": model.name}
                choices = []
                for choice in chunk.get("choices") or []:
                    delta = {k: v for k, v in (choice.get("delta") or {}).items()
                             if k in ("role", "content", "tool_calls", "refusal") and v is not None}
                    normalise_tool_calls(delta.get("tool_calls"), ids, with_index=True)
                    finish["tools"] |= bool(delta.get("tool_calls"))
                    for call in delta.get("tool_calls") or []:  # deltas carry the name once, arguments in pieces
                        whole = finish["calls"].setdefault((choice.get("index", 0), call["index"]), {"arguments": ""})
                        function = call.get("function") or {}
                        whole["name"] = function.get("name") or whole.get("name")
                        whole["arguments"] += function.get("arguments") or ""
                    finish["tool_chars"] += len(json.dumps(delta["tool_calls"])) if delta.get("tool_calls") else 0
                    text.append(delta.get("content") or "")
                    reason, index = choice.get("finish_reason"), choice.get("index", 0)
                    if reason:
                        reason = finish_reason(reason, any(i == index for i, _ in finish["calls"]))
                    finish["reason"] = reason or finish["reason"]
                    choices.append({"index": index, "delta": delta, "finish_reason": reason})
                if choices:
                    yield sse({**base, "choices": choices})
        except (upstream.UpstreamError, ValueError) as exc:
            await finish_billing("error")
            ctx.finish(502, "stream_interrupted")
            yield sse({"error": {"message": "Provider failed mid-stream; the response is incomplete",
                                 "type": "upstream_error", "code": "stream_interrupted"}})
            return
        await finish_billing()
        if embedding and scope_key and not finish["tools"]:
            try:
                await maybe_store(ctx, scope_key, query, embedding, model.name,
                                  [{"index": 0, "finish_reason": finish["reason"],
                                    "message": {"role": "assistant", "content": ctx.output}}])
            except Exception as exc:
                log.warning("request %s: answer not cached (%s)", ctx.id, type(exc).__name__)
        ctx.finish()
        maybe_shadow(ctx, body)
        if include_usage:
            yield sse({**base, "choices": [], "usage": usage_dict(ctx.prompt_tokens, ctx.completion_tokens)})
        yield "data: [DONE]\n\n"

    return CleanupStreamingResponse(events(), cleanup, media_type="text/event-stream",
                                    headers={**ctx.headers(), "cache-control": "no-cache"})


@app.get("/v1/models")
async def models(request: Request):
    await authenticate(app.state, request)
    names = [m for m in config.MODELS.values() if m.provider in app.state.providers]
    return {"object": "list", "data": [{"id": "auto", "object": "model", "owned_by": "tomato"}] +
            [{"id": m.name, "object": "model", "owned_by": m.provider} for m in names]}


@app.get("/")
async def index():
    """For people who open the gateway's address in a browser."""
    dashboard = config.env("RAILWAY_SERVICE_CONTROL_URL")
    return {"service": "Tomato AI gateway", "status": "running",
            "api": "POST /v1/chat/completions (needs a team key)", "health": "/healthz",
            "dashboard": f"https://{dashboard}" if dashboard else "served by the control service",
            "docs": "https://github.com/mayankpuvvala/tomato"}


@app.get("/healthz")
async def healthz():
    try:
        await app.state.redis.ping()
        await app.state.pool.fetchval("SELECT 1")
    except Exception:
        return JSONResponse({"ok": False}, status_code=503)
    states = {p: await app.state.limits.breaker_state(p) for p in app.state.providers}
    return {"ok": True, "breakers": states}


@app.get("/metrics")
async def metrics(request: Request):
    if not config.ENABLE_EVAL_HOOKS:
        sent = request.headers.get("authorization", "").encode()
        if not config.ADMIN_TOKEN or not secrets.compare_digest(sent, f"Bearer {config.ADMIN_TOKEN}".encode()):
            raise GatewayError(401, "invalid_api_key", "Admin token required")
    s = app.state
    values = {"tomato_requests_total": s.metrics["requests"], "tomato_errors_total": s.metrics["errors"],
              "tomato_fallbacks_total": s.metrics["fallbacks"], "tomato_cache_hits_total": s.metrics["cache_hits"],
              "tomato_cache_lookups_total": s.metrics["cache_lookups"],
              "tomato_rejected_too_large_total": s.metrics["too_large"],
              "tomato_trace_dropped_total": s.publisher.dropped, "tomato_trace_queue_depth": s.publisher.queue.qsize()}
    try:  # what is waiting in Redis for the workers, which the in-process queue above cannot show
        queued = await asyncio.wait_for(tracing.backlog(s.trace_redis), 1.0)
        for stream, (length, lag) in queued.items():
            name = "trace" if stream == tracing.TRACE_STREAM else stream
            values[f"tomato_{name}_stream_length"], values[f"tomato_{name}_stream_lag"] = length, lag
    except Exception as exc:
        log.warning("queue backlog unavailable: %s", type(exc).__name__)
    return PlainTextResponse("".join(f"{k} {v}\n" for k, v in values.items()))


if config.ENABLE_EVAL_HOOKS:
    @app.get("/api/eval/providers")
    async def eval_providers():
        return {"providers": sorted(app.state.providers)}

    @app.post("/api/eval/team")
    async def eval_team(request: Request):
        try:
            body = json.loads(await request.body() or b"{}")
            rpm = None if body.get("rpm") is None else int(body["rpm"])
            budget = None if body.get("budget_inr") is None else float(body["budget_inr"])
            topics = body.get("blocked_topics") or []
            if (not isinstance(topics, list) or not all(isinstance(t, str) for t in topics)
                    or (rpm is not None and not 0 <= rpm < 1e9) or (budget is not None and not 0 <= budget < 1e9)):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise GatewayError(400, "invalid_request_error", "expected {rpm?, budget_inr?, blocked_topics?}")
        # silently clamped: anonymous callers cannot mint more than the deployment allows
        if config.EVAL_MAX_BUDGET_INR is not None:
            budget = min(config.DEFAULT_BUDGET_INR if budget is None else budget, config.EVAL_MAX_BUDGET_INR)
        if config.EVAL_MAX_RPM is not None:
            rpm = min(config.DEFAULT_RPM if rpm is None else rpm, config.EVAL_MAX_RPM)
        try:
            team, _ = await db.create_team(app.state.pool, "eval-" + uuid.uuid4().hex[:8],
                                           budget_inr=budget, blocked_topics=topics)
            _, key = await db.create_key(app.state.pool, team["id"], rpm)
        except asyncpg.DataError:  # e.g. a NUL character in a topic
            raise GatewayError(400, "invalid_request_error", "a value is out of range or not valid text")
        return {"api_key": key}
