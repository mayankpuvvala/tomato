"""Analytics shared by the control API and the MCP server."""


async def usage(pool, team_id):
    row = await pool.fetchrow(
        "SELECT t.budget_inr, t.token_budget, COALESCE(SUM(l.cost_micro_inr),0) cost, "
        "COALESCE(SUM(l.prompt_tokens) FILTER (WHERE l.kind<>'embedding'),0) pt, "
        "COALESCE(SUM(l.completion_tokens),0) ct, COUNT(DISTINCT l.request_id) n "
        "FROM teams t LEFT JOIN usage_ledger l ON l.team_id=t.id AND l.created_at >= date_trunc('month', now(), 'UTC') "
        "WHERE t.id=$1 GROUP BY t.id", team_id)
    if not row:
        return None
    return {"spent_inr": row["cost"] / 1_000_000, "budget_inr": float(row["budget_inr"]),
            "token_budget": row["token_budget"], "prompt_tokens": row["pt"], "completion_tokens": row["ct"],
            "requests": row["n"]}


async def stats(pool, hours=24, team_id=None):
    where = "created_at > now() - make_interval(hours => $1) AND ($2::int IS NULL OR team_id = $2)"
    head = await pool.fetchrow(
        f"SELECT COUNT(*) n, COUNT(*) FILTER (WHERE status >= 500) errors, "
        f"percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) p50, "
        f"percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) p95, "
        f"percentile_cont(0.5) WITHIN GROUP (ORDER BY (data->>'overhead_ms')::float8) o50, "
        f"percentile_cont(0.95) WITHIN GROUP (ORDER BY (data->>'overhead_ms')::float8) o95, "
        f"AVG(CASE WHEN cache_hit THEN 1.0 ELSE 0 END) "  # hits / lookups, as in /metrics
        f"FILTER (WHERE data->>'cache' IN ('hit','miss')) hit_rate, "
        f"COUNT(*) FILTER (WHERE fallback) fallbacks FROM traces WHERE {where}", hours, team_id)
    spend = await pool.fetch(
        "SELECT t.id team_id, t.name team, SUM(l.cost_micro_inr)/1000000.0 cost_inr FROM usage_ledger l "
        "JOIN teams t ON t.id=l.team_id WHERE l.created_at > now() - make_interval(hours => $1) "
        "AND ($2::int IS NULL OR l.team_id=$2) GROUP BY t.id ORDER BY 3 DESC", hours, team_id)
    failures = await pool.fetch(
        f"SELECT a->>'provider' p, COUNT(*) n FROM traces, jsonb_array_elements(data->'attempts') a "
        # not the provider's fault: the caller's bad request, or a failure simulated with the chaos header
        f"WHERE {where} AND (a->>'status')::int NOT IN (0,200,400,413,422) "
        f"AND COALESCE(a->>'error','') NOT LIKE 'chaos%' GROUP BY 1", hours, team_id)
    ab = await pool.fetch(
        f"SELECT t.id team_id, t.name team, r.data->>'variant' variant, r.data->>'model' model, COUNT(*) n, "
        f"AVG(r.latency_ms) latency, AVG(r.cost_inr) cost, AVG((r.status>=500)::int) error_rate "
        f"FROM (SELECT * FROM traces WHERE {where} AND data->>'variant' IS NOT NULL) r "
        f"JOIN teams t ON t.id=r.team_id GROUP BY t.id, 3, 4 ORDER BY t.id, 3, 4", hours, team_id)
    return {"requests": head["n"], "errors": head["errors"],
            "error_rate": head["errors"] / head["n"] if head["n"] else 0,
            "p50_ms": head["p50"], "p95_ms": head["p95"],
            "overhead_p50_ms": head["o50"], "overhead_p95_ms": head["o95"], "cache_hit_rate": float(head["hit_rate"] or 0),
            "fallbacks": head["fallbacks"],
            "spend_by_team": [{"team_id": r["team_id"], "team": r["team"], "cost_inr": float(r["cost_inr"])} for r in spend],
            "provider_failures": {r["p"]: r["n"] for r in failures},
            "ab": [{"team_id": r["team_id"], "team": r["team"], "variant": r["variant"], "model": r["model"], "requests": r["n"], "avg_latency_ms": r["latency"],
                    "avg_cost_inr": float(r["cost"] or 0), "error_rate": float(r["error_rate"] or 0)} for r in ab]}


async def traces(pool, team_id=None, request_id=None, correlation_id=None, limit=50):
    rows = await pool.fetch(
        "SELECT data FROM traces WHERE ($1::int IS NULL OR team_id=$1) AND ($2::text IS NULL OR request_id=$2) "
        "AND ($3::text IS NULL OR correlation_id=$3) ORDER BY created_at DESC LIMIT $4",
        team_id, request_id, correlation_id, max(1, min(limit, 500)))
    return [r["data"] for r in rows]
