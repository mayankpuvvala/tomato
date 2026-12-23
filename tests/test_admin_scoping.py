import httpx
import pytest

from helpers import (NO_CACHE, admin, as_list, chat, make_team, ok, trace_for, traces, uid,
                     usage)


@pytest.fixture
def pair(stack):
    return make_team(stack), make_team(stack)


def test_team_admin_own_resources(stack, pair):
    mine, _ = pair
    token, base = mine["admin_token"], f"/admin/teams/{mine['id']}"
    assert ok(admin(stack, "GET", base, token))["id"] == mine["id"]
    ok(admin(stack, "PATCH", base, token, json={"blocked_topics": ["spam"]}))
    assert ok(admin(stack, "GET", base))["blocked_topics"] == ["spam"]
    assert ok(admin(stack, "GET", f"{base}/usage", token))["budget_inr"] == 5000

    created = ok(admin(stack, "POST", f"{base}/keys", token, json={"rpm": 10}))
    assert chat(stack, created["api_key"]).status_code == 200
    listed = admin(stack, "GET", f"{base}/keys", token)
    assert len(as_list(ok(listed))) == 2
    assert created["api_key"] not in listed.text and mine["api_key"] not in listed.text

    ok(admin(stack, "DELETE", f"/admin/keys/{created['id']}", token))
    assert chat(stack, created["api_key"]).status_code == 401


def test_team_admin_cannot_change_budgets(stack, pair):
    mine, _ = pair
    for patch in ({"budget_inr": 999999}, {"token_budget": 999999},
                  {"blocked_topics": [], "budget_inr": 999999}):
        response = admin(stack, "PATCH", f"/admin/teams/{mine['id']}", mine["admin_token"], json=patch)
        assert response.status_code == 403, (patch, response.text)
    assert usage(stack, mine["id"])["budget_inr"] == 5000


def test_team_admin_cannot_touch_other_team(stack, pair):
    mine, other = pair
    base = f"/admin/teams/{other['id']}"
    forbidden = [
        ("GET", base, None),
        ("PATCH", base, {"blocked_topics": ["x"]}),
        ("GET", f"{base}/usage", None),
        ("GET", f"{base}/keys", None),
        ("POST", f"{base}/keys", {"rpm": 5}),
        ("DELETE", f"/admin/keys/{other['key_id']}", None),
        ("GET", f"/admin/traces?team_id={other['id']}", None),
        ("GET", "/admin/teams", None),
        ("POST", "/admin/teams", {"name": uid("x")}),
        ("GET", "/admin/stats", None),
        ("POST", "/admin/prompts", {"name": uid("p"), "messages": [{"role": "user", "content": "x"}]}),
    ]
    for method, path, body in forbidden:
        response = admin(stack, method, path, mine["admin_token"], json=body)
        assert response.status_code == 403, (method, path, response.status_code, response.text)
    assert chat(stack, other["api_key"]).status_code == 200, "other team's key must survive"


def test_team_admin_sees_only_own_traces(stack, pair):
    mine, other = pair
    for team in pair:
        response = chat(stack, team["api_key"], headers=NO_CACHE)
        trace_for(stack, response)
    seen = as_list(ok(admin(stack, "GET", "/admin/traces", mine["admin_token"])))
    assert seen and {t["team_id"] for t in seen} == {mine["id"]}
    theirs = traces(stack, team_id=other["id"])[0]["request_id"]
    response = admin(stack, "GET", f"/admin/traces?request_id={theirs}", mine["admin_token"])
    assert response.status_code == 403 or as_list(response.json()) == []


@pytest.mark.parametrize("who", ["none", "garbage", "api_key"])
def test_admin_requires_admin_token(stack, pair, who):
    headers = {"none": {}, "garbage": {"Authorization": "Bearer nope"},
               "api_key": {"Authorization": f"Bearer {pair[0]['api_key']}"}}[who]
    response = httpx.get(f"{stack.control}/admin/teams", headers=headers)
    assert response.status_code in (401, 403)


def test_admin_token_is_not_a_gateway_key(stack, pair):
    for token in (stack.admin_token, pair[0]["admin_token"]):
        assert chat(stack, token).status_code == 401
