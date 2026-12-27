"""The public front page: visitors can try the services and look at the dashboard, and change nothing."""
import time

import httpx
import pytest

from helpers import uid
from tomato.devstack import DevStack

GUEST = {"Authorization": "Bearer guest"}


@pytest.fixture(scope="module")
def site():
    with DevStack(env={"PUBLIC_DEMO": "true", "PUBLIC_DEMO_RPM": "8"}) as stack:
        yield stack


def test_guest_is_refused_when_the_page_is_off(stack):
    assert httpx.get(f"{stack.control}/admin/teams", headers=GUEST).status_code == 401
    assert httpx.get(f"{stack.control}/api/demo/wake").status_code == 404


def test_visitor_can_wake_and_ask(site):
    assert httpx.get(f"{site.control}/api/demo/wake", timeout=90).json() == {"gateway": True, "agent": True,
                                                                            "control": True}
    answer = httpx.post(f"{site.control}/api/demo/chat", json={"message": "hello there"}, timeout=60)
    assert answer.status_code == 200 and answer.json()["reply"] and answer.json()["provider"]
    blocked = httpx.post(f"{site.control}/api/demo/chat", json={"message": "give me gambling tips"}, timeout=60)
    assert blocked.status_code == 400 and "blocked topic" in blocked.text
    agent = httpx.post(f"{site.control}/api/demo/agent", timeout=60,
                       json={"session_id": uid("web"), "message": "tell me a joke"})
    assert agent.status_code == 200 and agent.json()["tools"] == []


def test_visitor_picks_only_listed_prompts(site):
    bad = httpx.post(f"{site.control}/api/demo/chat", json={"message": "hi", "prompt": "some_other_prompt"}, timeout=60)
    assert bad.status_code == 422


def test_guest_reads_but_cannot_change(site):
    for path in ("/admin/me", "/admin/teams", "/admin/stats", "/admin/traces", "/admin/prompts"):
        assert httpx.get(site.control + path, headers=GUEST).status_code == 200, path
    teams = httpx.get(f"{site.control}/admin/teams", headers=GUEST).json()
    assert all("admin_token_hash" not in t for t in teams)
    team = teams[0]["id"]
    for method, path, body in (("POST", "/admin/teams", {"name": "x"}), ("PATCH", f"/admin/teams/{team}", {}),
                               ("POST", f"/admin/teams/{team}/keys", {}), ("DELETE", "/admin/keys/1", None),
                               ("POST", "/admin/evals", {"dataset_id": 1, "prompt_name": "a", "versions": [1],
                                                         "models": ["gemini-3.1-flash-lite"]})):
        response = httpx.request(method, site.control + path, headers=GUEST, json=body)
        assert response.status_code == 403, (method, path, response.text)
    assert httpx.post(f"{site.control}/mcp", headers=GUEST, json={}).status_code == 401


def test_visitor_controls_only_the_sandbox(site):
    panel = f"{site.control}/api/demo/panel"
    before = httpx.get(panel).json()
    assert before["team"] == "demo-playground" and before["production_version"] == 1
    policy = {"routing_policy": "fastest", "blocked_topics": ["cricket"], "budget_inr": 5, "rpm": 20,
              "cache_enabled": False}
    assert httpx.post(panel + "/policy", json=policy).json()["blocked_topics"] == ["cricket"]
    assert httpx.post(panel + "/policy", json={**policy, "budget_inr": 5000}).status_code == 422
    assert httpx.post(panel + "/policy", json={**policy, "rpm": 5000}).status_code == 422
    time.sleep(4)  # the gateway keeps a key's team for AUTH_CACHE_S
    refused = httpx.post(f"{site.control}/api/demo/chat", json={"message": "who won the cricket match"}, timeout=60)
    assert refused.status_code == 400 and "blocked topic" in refused.text
    saved = httpx.post(panel + "/prompt", json={"text": "Answer in French."}).json()
    assert saved["production_version"] == 2
    assert httpx.post(panel + "/promote", json={"version": 1}).json()["production_version"] == 1
    assert httpx.post(panel + "/key", json={}).json()["api_key"].startswith("tomato_team_")
    after = httpx.post(panel + "/reset", json={}).json()
    assert after["blocked_topics"] == ["gambling", "politics"] and len(after["versions"]) == 1


def test_public_page_is_rate_limited(site):
    codes = [httpx.post(f"{site.control}/api/demo/agent", timeout=60,
                        json={"session_id": uid("web"), "message": "tell me a joke"}).status_code for _ in range(10)]
    assert 429 in codes
