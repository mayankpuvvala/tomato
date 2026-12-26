"""The items left open after the audit: embedding budget hold, /v1/models auth, romanized Hindi digits,
provider-failure counting, per-team A/B figures, stricter eval grading and run-once migrations."""
import asyncio
import json

import asyncpg
import httpx
import pytest

from helpers import GROQ, NO_CACHE, admin, chat, make_team, ok, user, wait_for
from tomato import db, guardrails, queries
from tomato.workers.evals import grade


def test_models_needs_a_key(stack, key):
    assert httpx.get(f"{stack.gateway}/v1/models").status_code == 401
    listed = httpx.get(f"{stack.gateway}/v1/models", headers={"Authorization": f"Bearer {key}"})
    assert listed.status_code == 200 and listed.json()["data"][0]["id"] == "auto"


@pytest.mark.parametrize("text", [
    "mera number nau aath saat chhe paanch char teen do ek shunya hai",
    "call nine aath seven chhe five char three do one zero",
])
def test_romanized_hindi_digits_are_redacted(text):
    assert "[PHONE_REDACTED]" in guardrails.redact(text)[0]


def test_ordinary_english_is_not_a_phone_number():
    text = "I sat at home, what do I do with one or two orders? Do one thing: char the paneer."
    assert guardrails.redact(text) == (text, 0)


def test_a_json_case_with_expected_text_checks_both():
    case = {"match": "json_schema", "expected": "food",
            "schema": {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}}
    assert grade(case, '{"answer": "Tomato delivers food."}')
    assert not grade(case, '{"answer": "A productivity timer."}')
    assert not grade(case, "food")
    assert grade({**case, "expected": ""}, '{"answer": "anything"}')


def test_simulated_failures_are_not_provider_failures(stack, healed):
    team = make_team(stack)
    ok(chat(stack, team["api_key"], model="auto", headers={**NO_CACHE, "X-Tomato-Chaos": "fail-provider=groq"}))

    async def read():  # the admin API reports all teams together, so ask the query for this team alone
        conn = await asyncpg.connect(stack.pg.get_uri())
        await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
        try:
            return await queries.stats(conn, 24, team["id"])
        finally:
            await conn.close()

    def stats():
        found = asyncio.run(read())
        return found if found["requests"] >= 1 else None

    assert wait_for(stats)["provider_failures"] == {}


def test_ab_figures_are_per_team(stack):
    teams = [make_team(stack), make_team(stack)]
    for team in teams:
        ok(admin(stack, "PATCH", f"/admin/teams/{team['id']}", json={"ab": {"model": GROQ, "pct": 100}}))
        ok(chat(stack, team["api_key"], model="auto", headers=NO_CACHE))
    wanted = {t["id"] for t in teams}

    def rows():
        found = [r for r in ok(admin(stack, "GET", "/admin/stats"))["ab"] if r["team_id"] in wanted]
        return found if len(found) == 2 else None

    assert [r["requests"] for r in wait_for(rows)] == [1, 1]


def test_embedding_is_not_bought_without_budget_for_it(stack):
    team = make_team(stack, budget_inr=0)
    reply = chat(stack, team["api_key"], messages=user("What is the capital of France?"), model="auto")
    assert reply.status_code == 429


def test_migrations_run_once_in_order(stack, tmp_path):
    (tmp_path / "900_a.sql").write_text("CREATE TABLE migration_probe (id INT)")
    (tmp_path / "901_b.sql").write_text("ALTER TABLE migration_probe ADD COLUMN note TEXT")
    (tmp_path / "902_bad.sql").write_text("CREATE TABLE migration_half (id INT); SELECT nonsense")

    async def run():
        conn = await asyncpg.connect(stack.pg.get_uri())
        try:
            with pytest.raises(asyncpg.PostgresError):
                await db.apply_migrations(conn, tmp_path)
            (tmp_path / "902_bad.sql").unlink()
            again = await db.apply_migrations(conn, tmp_path)
            half = await conn.fetchval("SELECT to_regclass('migration_half')")
            baseline = await conn.fetchval("SELECT 1 FROM schema_migrations WHERE name='001_baseline.sql'")
            return again, half, baseline
        finally:
            await conn.close()

    assert asyncio.run(run()) == ([], None, 1)
