"""Atomic rate limits, budget reservations and circuit breakers in Redis (shared by all gateway replicas)."""
import time
from datetime import datetime, timezone

from . import config

# Sliding 60 s window.
_RATE = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1] - 60000)
local n = redis.call('ZCARD', KEYS[1])
if n >= tonumber(ARGV[2]) then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  if #oldest == 0 then return {0, 60000} end
  return {0, math.ceil(oldest[2] + 60000 - ARGV[1])}
end
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[3])
redis.call('PEXPIRE', KEYS[1], 61000)
return {1, 0}
"""

# KEYS: budget hash, reservation hash, expiry zset.  ARGV: now, ttl, id, cost, tokens, cost_limit, token_limit
_RESERVE = """
if redis.call('HEXISTS', KEYS[1], 'loaded') == 0 then return 'unloaded' end
for _, id in ipairs(redis.call('ZRANGEBYSCORE', KEYS[3], '-inf', ARGV[1])) do
  local v = redis.call('HGET', KEYS[2], id)
  if v then
    local c, t = string.match(v, '(%d+):(%d+)')
    redis.call('HINCRBY', KEYS[1], 'res_cost', -tonumber(c))
    redis.call('HINCRBY', KEYS[1], 'res_tokens', -tonumber(t))
    redis.call('HDEL', KEYS[2], id)
  end
  redis.call('ZREM', KEYS[3], id)
end
local spent = tonumber(redis.call('HGET', KEYS[1], 'cost') or '0')
local res = tonumber(redis.call('HGET', KEYS[1], 'res_cost') or '0')
local tok = tonumber(redis.call('HGET', KEYS[1], 'tokens') or '0')
local restok = tonumber(redis.call('HGET', KEYS[1], 'res_tokens') or '0')
if spent >= tonumber(ARGV[6]) or spent + res + tonumber(ARGV[4]) > tonumber(ARGV[6]) then return 'inr' end
if tonumber(ARGV[7]) >= 0 and (tok >= tonumber(ARGV[7]) or tok + restok + tonumber(ARGV[5]) > tonumber(ARGV[7])) then return 'tokens' end
redis.call('HINCRBY', KEYS[1], 'res_cost', ARGV[4])
redis.call('HINCRBY', KEYS[1], 'res_tokens', ARGV[5])
redis.call('HSET', KEYS[2], ARGV[3], ARGV[4] .. ':' .. ARGV[5])
redis.call('ZADD', KEYS[3], ARGV[1] + ARGV[2], ARGV[3])
return 'ok'
"""

# Release the reservation (if still there) and add actual spend.  ARGV: id, cost, tokens
_SETTLE = """
local v = redis.call('HGET', KEYS[2], ARGV[1])
if v then
  local c, t = string.match(v, '(%d+):(%d+)')
  redis.call('HINCRBY', KEYS[1], 'res_cost', -tonumber(c))
  redis.call('HINCRBY', KEYS[1], 'res_tokens', -tonumber(t))
  redis.call('HDEL', KEYS[2], ARGV[1])
  redis.call('ZREM', KEYS[3], ARGV[1])
end
-- After a flush the totals are rebuilt from the ledger (already written), so do not start them from zero here.
if redis.call('HEXISTS', KEYS[1], 'loaded') == 1 then
  redis.call('HINCRBY', KEYS[1], 'cost', ARGV[2])
  redis.call('HINCRBY', KEYS[1], 'tokens', ARGV[3])
end
return 1
"""

_INIT = """
if redis.call('HSETNX', KEYS[1], 'loaded', 1) == 1 then
  redis.call('HSET', KEYS[1], 'cost', ARGV[1], 'tokens', ARGV[2])
end
return 1
"""

# Circuit breaker.  ARGV: now_ms, cooldown_ms, probe_ttl_ms
_ALLOW = """
local state = redis.call('HGET', KEYS[1], 'state') or 'closed'
if state == 'closed' then return 'closed' end
if state == 'open' then
  if ARGV[1] - tonumber(redis.call('HGET', KEYS[1], 'opened_at')) < tonumber(ARGV[2]) then return 'open' end
  redis.call('HSET', KEYS[1], 'state', 'half_open')
end
if redis.call('SET', KEYS[2], '1', 'NX', 'PX', ARGV[3]) then return 'probe' end
return 'open'
"""

# ARGV: ok(1/0), now_ms, threshold
_RECORD = """
if ARGV[1] == '1' then
  redis.call('DEL', KEYS[1], KEYS[2])
  return 'closed'
end
local state = redis.call('HGET', KEYS[1], 'state') or 'closed'
local failures = redis.call('HINCRBY', KEYS[1], 'failures', 1)
redis.call('DEL', KEYS[2])
if state == 'half_open' or failures >= tonumber(ARGV[3]) then
  redis.call('HSET', KEYS[1], 'state', 'open', 'opened_at', ARGV[2])
  return 'open'
end
return state
"""


EVAL_POOL = "eval-pool"


def _now_ms():
    return int(time.time() * 1000)


def period():
    return datetime.now(timezone.utc).strftime("%Y-%m")


class Limits:
    def __init__(self, redis, pool):
        self.redis, self.pool = redis, pool

    async def admit(self, key_id, rpm, request_id, team):
        """Rate limit check and the spend that exhausted() needs, in one round trip.
        Returns (seconds to wait or None if allowed, spend)."""
        pipe = self.redis.pipeline(transaction=False)
        pipe.eval(_RATE, 1, f"rl:{key_id}", _now_ms(), rpm, request_id)
        pipe.hmget(self._keys(team["id"])[0], "cost", "tokens", "loaded")
        if self._pooled(team):
            pipe.hmget(self._keys(EVAL_POOL)[0], "cost", "loaded")
        (allowed, wait_ms), *spend = await pipe.execute()
        return (None if int(allowed) else max(1, int(int(wait_ms) / 1000) + 1)), spend

    def _keys(self, team_id):
        base = f"bud:{{{team_id}}}:{period()}"
        return [base, base + ":res", base + ":exp"]

    async def _load(self, team_id):
        """After a Redis flush or restart, rebuild this month's spend from the durable ledger."""
        key = self._keys(team_id)[0]
        if await self.redis.hexists(key, "loaded"):
            return
        # EVAL_POOL is every eval- team together
        where, args = ("team_id IN (SELECT id FROM teams WHERE name LIKE 'eval-%')", ()) if team_id == EVAL_POOL \
            else ("team_id=$1", (team_id,))
        row = await self.pool.fetchrow(
            "SELECT COALESCE(SUM(cost_micro_inr),0) c, COALESCE(SUM(prompt_tokens+completion_tokens) FILTER (WHERE kind<>'embedding'),0) t "
            f"FROM usage_ledger WHERE {where} AND created_at >= date_trunc('month', now(), 'UTC')", *args)
        await self.redis.eval(_INIT, 1, key, int(row["c"]), int(row["t"]))

    @staticmethod
    def cost_limit(team):
        return int(float(team["budget_inr"]) * 1_000_000)

    @staticmethod
    def _pooled(team):
        """Whether the platform-wide eval ceiling applies to this team."""
        return config.EVAL_TOTAL_BUDGET_INR is not None and team["name"].startswith("eval-")

    async def exhausted(self, team, spend):
        """spend is what admit() read. Totals missing from Redis are first rebuilt from the ledger."""
        key = self._keys(team["id"])[0]
        cost, tokens, loaded = spend[0]
        if loaded is None:
            await self._load(team["id"])
            cost, tokens = await self.redis.hmget(key, "cost", "tokens")
        if int(cost or 0) >= self.cost_limit(team):
            return "inr"
        if team["token_budget"] is not None and int(tokens or 0) >= team["token_budget"]:
            return "tokens"
        if self._pooled(team):
            spent, loaded = spend[1]
            if loaded is None:
                await self._load(EVAL_POOL)
                spent = await self.redis.hget(self._keys(EVAL_POOL)[0], "cost")
            if int(spent or 0) >= int(config.EVAL_TOTAL_BUDGET_INR * 1_000_000):
                return "inr"
        return None

    async def _reserve(self, team_id, reservation_id, cost, tokens, cost_limit, token_limit):
        while True:
            result = await self.redis.eval(
                _RESERVE, 3, *self._keys(team_id), int(time.time()), config.RESERVATION_TTL_S,
                reservation_id, cost, tokens, cost_limit, token_limit)
            if result != "unloaded":
                return None if result == "ok" else result
            await self._load(team_id)

    async def reserve(self, team, reservation_id, cost, tokens):
        """Returns None on success, else which budget is exhausted ('inr' or 'tokens')."""
        token_limit = -1 if team["token_budget"] is None else team["token_budget"]
        short = await self._reserve(team["id"], reservation_id, cost, tokens, self.cost_limit(team), token_limit)
        if not short and self._pooled(team):
            short = await self._reserve(EVAL_POOL, reservation_id, cost, tokens,
                                        int(config.EVAL_TOTAL_BUDGET_INR * 1_000_000), -1)
            if short:
                await self.redis.eval(_SETTLE, 3, *self._keys(team["id"]), reservation_id, 0, 0)
        return short

    async def allow_and_reserve(self, provider, team, reservation_id, cost, tokens):
        """breaker_allow() and reserve() in one round trip. Returns (breaker state, exhausted budget or None)."""
        token_limit = -1 if team["token_budget"] is None else team["token_budget"]
        budgets = [(team["id"], self.cost_limit(team), token_limit)]
        if self._pooled(team):
            budgets.append((EVAL_POOL, int(config.EVAL_TOTAL_BUDGET_INR * 1_000_000), -1))
        pipe = self.redis.pipeline(transaction=False)
        pipe.eval(_ALLOW, 2, f"cb:{provider}", f"cb:{provider}:probe", _now_ms(),
                  int(config.CB_COOLDOWN_S * 1000), int(config.UPSTREAM_TIMEOUT_S * 1000))
        for budget_id, cost_limit, limit in budgets:
            pipe.eval(_RESERVE, 3, *self._keys(budget_id), int(time.time()), config.RESERVATION_TTL_S,
                      reservation_id, cost, tokens, cost_limit, limit)
        state, *results = await pipe.execute()
        if state != "open" and all(result == "ok" for result in results):
            return state, None
        for (budget_id, _, _), result in zip(budgets, results):  # undo, then reserve() sorts out why
            if result == "ok":
                await self.redis.eval(_SETTLE, 3, *self._keys(budget_id), reservation_id, 0, 0)
        if state == "open":
            return state, None
        return state, await self.reserve(team, reservation_id, cost, tokens)

    async def settle(self, team, reservation_id, cost, tokens):
        await self.redis.eval(_SETTLE, 3, *self._keys(team["id"]), reservation_id, cost, tokens)
        if self._pooled(team):
            await self.redis.eval(_SETTLE, 3, *self._keys(EVAL_POOL), reservation_id, cost, tokens)

    async def breaker_allow(self, provider):
        """'closed' or 'probe' means go; 'open' means skip."""
        return await self.redis.eval(_ALLOW, 2, f"cb:{provider}", f"cb:{provider}:probe", _now_ms(),
                                     int(config.CB_COOLDOWN_S * 1000), int(config.UPSTREAM_TIMEOUT_S * 1000))

    async def breaker_record(self, provider, ok):
        return await self.redis.eval(_RECORD, 2, f"cb:{provider}", f"cb:{provider}:probe",
                                     1 if ok else 0, _now_ms(), config.CB_THRESHOLD)

    async def breaker_release_probe(self, provider):
        await self.redis.delete(f"cb:{provider}:probe")

    async def breaker_state(self, provider):
        return await self.redis.hget(f"cb:{provider}", "state") or "closed"
