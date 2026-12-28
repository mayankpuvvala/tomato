import asyncio
import hashlib
import json
import secrets
from pathlib import Path

import asyncpg

from . import config

MIGRATIONS = Path(__file__).parent / "sql" / "migrations"


async def _init(conn):
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def connect(size=20, migrate=True, reset=None, min_size=1):
    for attempt in range(1, 11):
        try:
            if migrate:
                await run_migrations()
            # An idle connection is closed after this long, so that a quiet service and its database can sleep.
            return await asyncpg.create_pool(
                config.DATABASE_URL, min_size=min_size, max_size=size, init=_init, reset=reset,
                max_inactive_connection_lifetime=min(300, config.IDLE_SLEEP_S or 300))
        except (OSError, asyncpg.CannotConnectNowError, asyncpg.ConnectionDoesNotExistError):
            if not config.IDLE_SLEEP_S or attempt == 10:  # a sleeping database takes a moment to answer
                raise
            await asyncio.sleep(2)


async def apply_migrations(conn, folder=MIGRATIONS):
    """Runs each .sql file once, in name order, each in its own transaction. Never edit an applied file: add one."""
    await conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                       "(name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
    done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
    applied = []
    for path in sorted(folder.glob("*.sql")):
        if path.name in done:
            continue
        async with conn.transaction():
            await conn.execute(path.read_text(encoding="utf-8"))
            await conn.execute("INSERT INTO schema_migrations (name) VALUES ($1)", path.name)
        applied.append(path.name)
    return applied


async def run_migrations():
    """An advisory lock stops services that start together from racing."""
    conn = await asyncpg.connect(config.DATABASE_URL)
    try:
        await conn.execute("SELECT pg_advisory_lock(727274)")
        await apply_migrations(conn)
        if config.INTERNAL_API_KEY:
            await _ensure_internal(conn)
    finally:
        await conn.close()  # closing releases the lock


async def _ensure_internal(conn):
    if await conn.fetchval("SELECT 1 FROM api_keys WHERE key_hash=$1", hash_key(config.INTERNAL_API_KEY)):
        return
    team_id = await conn.fetchval(
        "INSERT INTO teams (name, budget_inr, cache_enabled, cache_threshold, cache_ttl_s) "
        "VALUES ('platform-internal', 100000, FALSE, $1, $2) RETURNING id",
        config.CACHE_THRESHOLD, config.CACHE_TTL_S)
    await conn.execute("INSERT INTO api_keys (team_id, key_hash, prefix, rpm) VALUES ($1,$2,$3,100000)",
                       team_id, hash_key(config.INTERNAL_API_KEY), config.INTERNAL_API_KEY[:12])


def hash_key(key: str) -> str:
    # Keys are 32 random bytes, so a fast hash is enough (no password stretching needed).
    return hashlib.sha256(key.encode()).hexdigest()


def new_secret(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


async def create_team(pool, name, *, budget_inr=None, token_budget=None, routing_policy="cheapest",
                      blocked_topics=None, cache_enabled=True, cache_threshold=None, cache_ttl_s=None):
    admin_token = new_secret("tomato_admin_")
    row = await pool.fetchrow(
        "INSERT INTO teams (name, budget_inr, token_budget, routing_policy, blocked_topics, cache_enabled, "
        "cache_threshold, cache_ttl_s, admin_token_hash) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING *",
        name, config.DEFAULT_BUDGET_INR if budget_inr is None else budget_inr, token_budget, routing_policy,
        blocked_topics or [], cache_enabled,
        config.CACHE_THRESHOLD if cache_threshold is None else cache_threshold,
        config.CACHE_TTL_S if cache_ttl_s is None else cache_ttl_s, hash_key(admin_token))
    return dict(row), admin_token


async def create_key(pool, team_id, rpm=None):
    key = new_secret("tomato_team_")
    key_id = await pool.fetchval(
        "INSERT INTO api_keys (team_id, key_hash, prefix, rpm) VALUES ($1,$2,$3,$4) RETURNING id",
        team_id, hash_key(key), key[:18], config.DEFAULT_RPM if rpm is None else rpm)
    return key_id, key
