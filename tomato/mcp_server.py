"""MCP server over the platform. stdio: `python -m tomato.mcp_server`; HTTP: /mcp on the control service."""
import asyncio

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from . import db, queries

mcp = FastMCP("tomato-ai-platform", stateless_http=True, json_response=True, streamable_http_path="/",
              # /mcp requires the admin token, and deployed hostnames are not known in advance.
              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
_pool = None


async def pool():
    global _pool
    if _pool is None:
        _pool = await db.connect(size=3, migrate=False)
    return _pool


def set_pool(value):
    global _pool
    _pool = value


@mcp.tool()
async def spend_by_team(days_ago: int = 1) -> list[dict]:
    """INR spend per team for one UTC day, highest first. days_ago=1 is yesterday, 0 is today."""
    rows = await (await pool()).fetch(
        "SELECT t.name team, SUM(l.cost_micro_inr)/1000000.0 cost_inr, COUNT(DISTINCT l.request_id) requests "
        "FROM usage_ledger l JOIN teams t ON t.id=l.team_id "
        "WHERE (l.created_at AT TIME ZONE 'UTC')::date = (now() AT TIME ZONE 'UTC')::date - $1::int "
        "AND t.name <> 'platform-internal' "  # evals and shadow calls, not a team
        "GROUP BY t.id ORDER BY 2 DESC", days_ago)
    return [{"team": r["team"], "cost_inr": float(r["cost_inr"]), "requests": r["requests"]} for r in rows]


@mcp.tool()
async def platform_stats(hours: int = 24) -> dict:
    """Latency percentiles, error rate, cache hit rate, fallbacks and provider failures."""
    return await queries.stats(await pool(), hours)


@mcp.tool()
async def recent_errors(limit: int = 10) -> list[dict]:
    """The latest failed requests (no message content)."""
    rows = await (await pool()).fetch(
        "SELECT data FROM traces WHERE status >= 400 ORDER BY created_at DESC LIMIT $1", max(1, min(limit, 50)))
    keys = ("request_id", "team_id", "status", "error_type", "model", "attempts")
    return [{k: r["data"].get(k) for k in keys} for r in rows]


if __name__ == "__main__":
    mcp.run()
