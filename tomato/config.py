"""Settings, provider registry and prices. Everything is overridable by environment variables."""
import os
from dataclasses import dataclass


def env(name, default=None):
    value = os.environ.get(name)
    return default if value in (None, "") else value


def flag(name, default=False):
    return str(env(name, default)).lower() in ("1", "true", "yes", "on")


DATABASE_URL = env("DATABASE_URL", "postgresql://tomato:tomato@localhost:5432/tomato")
REDIS_URL = env("REDIS_URL", "redis://localhost:6379/0")
# Optional separate Redis for the trace and shadow streams, so losing it does not stop requests.
TRACE_REDIS_URL = env("TRACE_REDIS_URL", REDIS_URL)


def _optional(name, kind):
    value = env(name)
    return None if value is None else kind(value)


# Caps on what the anonymous eval hook can mint and spend. Unset = no cap.
EVAL_MAX_BUDGET_INR = _optional("EVAL_MAX_BUDGET_INR", float)
EVAL_MAX_RPM = _optional("EVAL_MAX_RPM", int)
EVAL_TOTAL_BUDGET_INR = _optional("EVAL_TOTAL_BUDGET_INR", float)  # spend of all eval- teams per month
ENABLE_EVAL_HOOKS = flag("ENABLE_EVAL_HOOKS")
ADMIN_TOKEN = env("ADMIN_TOKEN", "")
INTERNAL_API_KEY = env("INTERNAL_API_KEY", "")  # key the eval/shadow worker uses on the gateway
GATEWAY_URL = env("GATEWAY_URL", "http://localhost:8000")

USD_INR = float(env("USD_INR", "85"))
UPSTREAM_TIMEOUT_S = float(env("UPSTREAM_TIMEOUT_S", "20"))
REQUEST_DEADLINE_S = float(env("REQUEST_DEADLINE_S", "60"))
MAX_ATTEMPTS_PER_PROVIDER = int(env("MAX_ATTEMPTS_PER_PROVIDER", "2"))
BACKOFF_BASE_S = float(env("BACKOFF_BASE_S", "0.2"))
CB_THRESHOLD = int(env("CB_THRESHOLD", "5"))
CB_COOLDOWN_S = float(env("CB_COOLDOWN_S", "30"))
# Serverless hosting (tomato/idle.py). 0 = stay connected for ever.
IDLE_SLEEP_S = float(env("IDLE_SLEEP_S", "0"))
WAKE_PORT = int(env("WAKE_PORT", "0"))  # where a worker listens to be woken
WAKE_URLS = [u.strip() for u in env("WAKE_URLS", "").split(",") if u.strip()]  # control plane: workers to wake
DEFAULT_MAX_TOKENS = int(env("DEFAULT_MAX_TOKENS", "1024"))
DEFAULT_RPM = int(env("DEFAULT_RPM", "600"))
DEFAULT_BUDGET_INR = float(env("DEFAULT_BUDGET_INR", "5000"))
RESERVATION_TTL_S = int(env("RESERVATION_TTL_S", "300"))

EMBEDDING_PROVIDER = env("EMBEDDING_PROVIDER", "gemini")
EMBEDDING_MODEL = env("EMBEDDING_MODEL", "gemini-embedding-001")
EMBEDDING_DIM = 768
EMBEDDING_USD_PER_M = float(env("EMBEDDING_USD_PER_M", "0.15"))
CACHE_THRESHOLD = float(env("CACHE_THRESHOLD", "0.92"))
CACHE_TTL_S = int(env("CACHE_TTL_S", "3600"))
AUTH_CACHE_S = float(env("AUTH_CACHE_S", "3"))
# Reworded questions that clear the similarity threshold are confirmed by the cheapest model; no answer = miss.
CACHE_VERIFY = flag("CACHE_VERIFY", True)
CACHE_VERIFY_TIMEOUT_S = float(env("CACHE_VERIFY_TIMEOUT_S", "2.5"))
REQUEST_LOG = flag("REQUEST_LOG", True)  # one JSON line per request on stdout, no content


@dataclass(frozen=True)
class Model:
    name: str
    provider: str
    in_usd: float   # USD per 1M input tokens (list price, not the free tier)
    out_usd: float
    latency_prior_ms: float
    quality_prior: float
    extra: tuple = ()  # provider-specific request fields

    def cost_micro_inr(self, prompt_tokens, completion_tokens):
        usd_micro = prompt_tokens * self.in_usd + completion_tokens * self.out_usd
        return int(round(usd_micro * USD_INR))


# List prices checked 2026-12-23 (ai.google.dev/gemini-api/docs/pricing). Groq prices: set from memory, not re-verified.
MODELS = {m.name: m for m in [
    Model("gemini-3.1-flash-lite", "gemini", 0.25, 1.50, 700, 0.70, (("reasoning_effort", "none"),)),
    Model("gemini-3.5-flash-lite", "gemini", 0.30, 2.50, 1100, 0.85, (("reasoning_effort", "none"),)),
    Model("openai/gpt-oss-20b", "groq", 0.075, 0.30, 500, 0.72, (("reasoning_effort", "low"),)),
    Model("openai/gpt-oss-120b", "groq", 0.15, 0.60, 900, 0.88, (("reasoning_effort", "low"),)),
    # optional third provider, on only when OPENAI_API_KEY is set (price not re-verified)
    Model("gpt-4o-mini", "openai", 0.15, 0.60, 800, 0.80),
]}


@dataclass
class Provider:
    name: str
    base_url: str
    keys: list


def _keys(*names):
    lowered = {k.lower(): v for k, v in os.environ.items()}
    found = []
    for name in names:
        for part in lowered.get(name.lower(), "").split(","):
            if part.strip() and part.strip() not in found:
                found.append(part.strip())
    return found


def providers():
    """Configured providers (those with at least one key)."""
    table = [
        Provider("gemini", env("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai"),
                 _keys("GEMINI_API_KEY", "GEMINI_API_KEY2", "Gemini_KEY")),
        Provider("groq", env("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
                 _keys("GROQ_API_KEY", "GROQ_API_KEY2")),
        Provider("openai", env("OPENAI_BASE_URL", "https://api.openai.com/v1"), _keys("OPENAI_API_KEY")),
    ]
    return {p.name: p for p in table if p.keys}
