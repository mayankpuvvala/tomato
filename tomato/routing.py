"""Orders candidate models for a request according to the team's policy."""
import hashlib
import time

from . import config

_quality = [0.0, {}]  # [expires_at, scores]

POLICIES = ("cheapest", "fastest", "best_quality")


async def observed(redis, pool, policy):
    """Live latency (Redis EWMA) and evaluated quality (eval runs); each is read only for the policy that uses it."""
    if policy == "fastest":
        names = list(config.MODELS)
        latency = await redis.mget([f"lat:{n}" for n in names])
        return {n: float(v) for n, v in zip(names, latency) if v}, {}
    if policy != "best_quality":
        return {}, {}
    if time.monotonic() >= _quality[0]:
        rows = await pool.fetch("SELECT model, quality FROM model_scores")
        _quality[:] = [time.monotonic() + config.AUTH_CACHE_S, {r["model"]: r["quality"] for r in rows}]
    return {}, _quality[1]


# One round trip, and concurrent requests cannot overwrite each other's sample.
_EWMA = """
local old = redis.call('GET', KEYS[1])
local ms = tonumber(ARGV[1])
if old then ms = 0.8 * tonumber(old) + 0.2 * ms end
redis.call('SET', KEYS[1], tostring(ms), 'EX', 3600)
return 1
"""


async def record_latency(redis, model, ms):
    await redis.eval(_EWMA, 1, f"lat:{model}", ms)


def order(policy, requested, allowed, providers, latency, quality, prompt_tokens):
    """Missing metrics fall back to the static priors in config; ties break on model name."""
    models = [m for m in config.MODELS.values()
              if m.provider in providers and (not allowed or m.name in allowed)]
    score = {
        "cheapest": lambda m: m.cost_micro_inr(prompt_tokens, 300),
        "fastest": lambda m: latency.get(m.name, m.latency_prior_ms),
        "best_quality": lambda m: -quality.get(m.name, m.quality_prior),
    }[policy if policy in POLICIES else "cheapest"]
    ranked = sorted(models, key=lambda m: (score(m), m.name))
    pinned = [m for m in ranked if m.name == requested]
    ranked = [m for m in ranked if m.name != requested]
    # Next candidate after a failure should be a different provider: one model per provider first.
    first, rest, seen = [], [], {m.provider for m in pinned}
    for model in ranked:
        (rest if model.provider in seen else first).append(model)
        seen.add(model.provider)
    return pinned + first + rest


def bucket(request_id):
    return int(hashlib.sha256(request_id.encode()).hexdigest()[:8], 16) % 100
