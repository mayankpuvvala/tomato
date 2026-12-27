"""Control-plane items from the audit: admin revoke/token budget/shadow report (G1), schema compliance in evals
(M6), upgrade of an existing database, and the demo seed script."""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import asyncpg

from helpers import GEMINI, GROQ, NO_CACHE, admin, chat, make_team, ok, uid, wait_for
from tomato import db

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


def run_eval(stack, cases):
    name = uid("prompt")
    ok(admin(stack, "POST", "/admin/prompts", json={"name": name, "messages": [{"role": "system", "content": "s"}]}))
    dataset = ok(admin(stack, "POST", "/admin/datasets", json={"name": uid("ds"), "cases": cases}))
    run = ok(admin(stack, "POST", "/admin/evals", json={
        "dataset_id": dataset["id"], "prompt_name": name, "versions": [1], "models": [GEMINI]}))

    def finished():
        result = ok(admin(stack, "GET", f"/admin/evals/{run['id']}"))
        assert result["status"] != "failed", result
        return result["status"] == "done" and result

    return wait_for(finished, timeout=60, interval=0.5)["summary"][0]


def test_eval_reports_schema_compliance(stack):
    stack.mock_set("gemini", contents=['{"answer": "yes"}', '{"answer": 5}', "plain words"])
    cases = [{"input": "one", "match": "json_schema", "schema": SCHEMA},
             {"input": "two", "match": "json_schema", "schema": SCHEMA},
             {"input": "three", "expected": "plain", "match": "contains"}]
    row = run_eval(stack, cases)
    assert row["schema_cases"] == 2 and row["schema_compliance"] == 0.5, row
    assert row["accuracy"] == 2 / 3


def test_eval_without_schema_cases_has_no_compliance(stack):
    row = run_eval(stack, [{"input": "x", "expected": "mock", "match": "contains"}])
    assert row["schema_cases"] == 0 and row["schema_compliance"] is None, row


def test_dataset_with_unusable_schema_is_refused(stack):
    response = admin(stack, "POST", "/admin/datasets", json={"name": uid("ds"), "cases": [
        {"input": "x", "match": "json_schema", "schema": {"type": "no-such-type"}}]})
    assert response.status_code == 400 and "invalid schema" in response.text, response.text


def test_existing_database_gains_the_new_column(stack):
    """A database from before the column existed (and before migrations were recorded) is upgraded in place."""

    async def scenario():
        conn = await asyncpg.connect(stack.env["DATABASE_URL"])
        query = ("SELECT 1 FROM information_schema.columns "
                 "WHERE table_name='eval_results' AND column_name='schema_valid'")
        try:
            await conn.execute("ALTER TABLE eval_results DROP COLUMN schema_valid")
            assert not await conn.fetchval(query)
            await conn.execute("DELETE FROM schema_migrations")
            await db.apply_migrations(conn)
            assert await db.apply_migrations(conn) == []  # and nothing on the next restart
            assert await conn.fetchval(query)
        finally:
            await conn.close()

    asyncio.run(scenario())


def test_super_admin_revokes_a_team_key(stack):
    team = make_team(stack)
    assert chat(stack, team["api_key"], headers=NO_CACHE).status_code == 200
    ok(admin(stack, "DELETE", f"/admin/keys/{team['key_id']}"))
    assert [k["revoked"] for k in ok(admin(stack, "GET", f"/admin/teams/{team['id']}/keys"))] == [True]
    wait_for(lambda: chat(stack, team["api_key"], headers=NO_CACHE).status_code == 401)


def test_token_budget_can_be_set_and_cleared(stack):
    team = make_team(stack, token_budget=1000)
    assert team["token_budget"] == 1000
    assert ok(admin(stack, "PATCH", f"/admin/teams/{team['id']}", json={"token_budget": 5}))["token_budget"] == 5
    assert ok(admin(stack, "PATCH", f"/admin/teams/{team['id']}", json={"token_budget": None}))["token_budget"] is None


def test_shadow_judge_rating():
    from tomato.workers.evals import rating
    assert rating("8") == 0.8 and rating(" 10/10. ") == 1.0 and rating("0") == 0.0
    assert rating("Five") is None and rating("11") is None and rating("") is None


def test_shadow_report_lists_samples(stack):
    team = make_team(stack, name=uid("shadow"))
    ok(admin(stack, "PATCH", f"/admin/teams/{team['id']}", json={"shadow": {"model": GROQ, "pct": 100}}))
    response = chat(stack, team["api_key"], "compare these two models", model=GEMINI, headers=NO_CACHE)
    assert response.status_code == 200, response.text
    request_id = response.headers["x-request-id"]

    def sample():
        report = ok(admin(stack, "GET", "/admin/shadow/report"))
        return next((s for s in report["samples"] if s["request_id"] == request_id), None)

    found = wait_for(sample, timeout=30, interval=0.5)
    assert found["shadow_model"] == GROQ and found["shadow_output"]


def seed(stack, *args):
    env = {**os.environ, "ADMIN_TOKEN": stack.admin_token, "CONTROL_URL": stack.control, "GATEWAY_URL": stack.gateway}
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "seed_demo.py"), *args], env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert stack.admin_token not in done.stdout and "tomato_admin_" not in done.stdout
    return done.stdout


def test_seed_demo_is_idempotent_and_prints_keys_only_on_request(stack):
    assert "tomato_team_" not in seed(stack)
    first = seed(stack, "--show-keys")
    assert first.count("tomato_team_") == 3, "one key per demo team"
    assert "tomato_team_" not in seed(stack, "--show-keys")

    teams = [t for t in ok(admin(stack, "GET", "/admin/teams")) if t["name"].startswith("demo-")]
    assert sorted(t["name"] for t in teams) == ["demo-capped", "demo-growth", "demo-support"]
    prompt = ok(admin(stack, "GET", "/admin/prompts/demo_support_reply"))
    assert len(prompt["versions"]) == 2 and prompt["production_version"] == 1
    datasets = [d for d in ok(admin(stack, "GET", "/admin/datasets")) if d["name"] == "demo-support-questions-v4"]
    assert len(datasets) == 1
