"""Regression tests for the ten findings of test round 1 (docs/TEST-ROUNDS.md)."""
import re
from pathlib import Path

import httpx
import pytest
from helpers import (NO_CACHE, STACK_ENV, admin, assert_error, chat, make_team, provider_calls, trace_for,
                     traces, user, wait_for)

from tomato import guardrails


def cache_state(stack, key, text, **headers):
    response = chat(stack, key, content=text, model="auto", headers=headers or None)
    assert response.status_code == 200, response.text
    return response.headers["x-tomato-cache"]


@pytest.mark.parametrize("first,second", [
    ("what is a glass of wine", "what is a wine glass"),
    ("what is a cup of tea", "explain tea cups"),
    ("what is new", "what is news"),
])
def test_1_cache_does_not_answer_a_different_question(stack, team, first, second):
    assert cache_state(stack, team["api_key"], first) == "miss"
    assert cache_state(stack, team["api_key"], second) == "miss"


@pytest.mark.parametrize("text,label", [
    ("aadhaar 1234 5678 9012", "AADHAAR"),
    ("aadhaar 1234-5678-9012", "AADHAAR"),
    ("my number is nine eight seven six five four three two one zero", "PHONE"),
])
def test_2_pii_never_reaches_the_provider(stack, team, text, label):
    assert chat(stack, team["api_key"], content=text, headers=NO_CACHE).status_code == 200
    sent = provider_calls(stack)[-1]["body"]["messages"][-1]["content"]
    assert f"[{label}_REDACTED]" in sent, sent


@pytest.mark.parametrize("limits", [{"budget_inr": 0.02}, {"token_budget": 1000}, {"token_budget": 300}])
def test_3_small_budget_allows_the_first_request_within_the_budget(stack, limits):
    team = make_team(stack, **limits)
    response = chat(stack, team["api_key"], content="hi", model="auto", headers=NO_CACHE)
    assert response.status_code == 200, response.text
    cap = provider_calls(stack)[-1]["body"]["max_tokens"]
    assert cap < 1024
    assert cap < limits.get("token_budget", 10_000)


def test_3_explicit_max_tokens_is_never_lowered(stack):
    team = make_team(stack, token_budget=300)
    assert_error(chat(stack, team["api_key"], content="hi", headers=NO_CACHE, max_tokens=1000), 429,
                 "budget_exceeded")
    assert provider_calls(stack) == []


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/admin/teams", {"name": "x", "budget_inr": 1e20}),
    ("POST", "/admin/teams", {"name": "x", "token_budget": 10 ** 30}),
    ("POST", "/admin/teams", {"name": "a\u0000b"}),
    ("POST", "/admin/prompts", {"name": "nul", "messages": [{"role": "user", "content": "a\u0000"}]}),
    ("GET", "/admin/teams/999999999999", None),
    ("GET", "/admin/traces?team_id=999999999999", None),
    ("DELETE", "/admin/keys/999999999999", None),
])
def test_4_bad_values_are_the_callers_fault(stack, method, path, body):
    response = admin(stack, method, path, json=body)
    assert response.status_code in (400, 404, 422), f"{response.status_code}: {response.text}"


def test_4_bad_eval_team_and_key_values(stack, team):
    assert httpx.post(f"{stack.gateway}/api/eval/team", json={"rpm": 10 ** 12}).status_code == 400
    response = admin(stack, "POST", f"/admin/teams/{team['id']}/keys", json={"rpm": 10 ** 12})
    assert response.status_code == 422, response.text


def test_5_cache_hit_names_its_provider_and_respects_chaos(stack, team):
    key = team["api_key"]
    first = chat(stack, key, content="name a popular sport", model="auto")
    hit = chat(stack, key, content="name a popular sport", model="auto")
    assert hit.headers["x-tomato-cache"] == "hit"
    provider = first.headers["x-tomato-provider"]
    assert hit.headers["x-tomato-provider"] == provider
    assert hit.headers["x-tomato-model"] == first.headers["x-tomato-model"]
    chaos = chat(stack, key, content="name a popular sport", model="auto",
                 headers={"X-Tomato-Chaos": f"fail-provider={provider}"})
    assert chaos.status_code == 200, chaos.text
    assert chaos.headers["x-tomato-provider"] != provider


def test_6_generated_correlation_ids_are_kept(stack, team):
    correlation = "agent-f886559900164d2b"
    response = chat(stack, team["api_key"], headers={**NO_CACHE, "X-Correlation-ID": correlation})
    assert trace_for(stack, response)["correlation_id"] == correlation
    assert guardrails.safe_id("call 9876543210") != "call 9876543210"


@pytest.mark.parametrize("text", ["stock-tips please", "what about a c.r.i.c.k.e.t", "cr1cket news"])
def test_7_topic_evasions_are_blocked(stack, text):
    team = make_team(stack, blocked_topics=["cricket", "stock tips"])
    assert_error(chat(stack, team["api_key"], content=text), 400, "content_blocked")


def test_8_redis_outage_is_503_and_recovers():
    from tomato.devstack import DevStack

    with DevStack(env=dict(STACK_ENV)) as s:
        key = s.new_team()
        process, _ = s.processes["redis"]
        process.kill()
        process.wait(10)
        response = chat(s, key, headers=NO_CACHE)
        assert_error(response, 503, "service_unavailable")
        assert response.headers["retry-after"]
        assert httpx.get(f"{s.gateway}/healthz", timeout=30).status_code == 503
        port = int(s.env["REDIS_URL"].rsplit(":", 1)[1].split("/")[0])
        s._spawn("redis", ["-m", "tomato.devredis", str(port)])
        s._wait_port(port, "redis")
        wait_for(lambda: chat(s, key, headers=NO_CACHE).status_code == 200)


def test_9_dashboard_hit_rate_is_hits_over_lookups(stack, team):
    key = team["api_key"]
    for text in ("name a calm lake", "name a calm lake"):
        chat(stack, key, content=text, model="auto")
    bypass = chat(stack, key, messages=user("name a calm lake"), headers=NO_CACHE)
    wait_for(lambda: traces(stack, request_id=bypass.headers["x-request-id"]))

    def agree():
        metrics = dict(line.split() for line in httpx.get(f"{stack.gateway}/metrics").text.splitlines())
        expected = int(metrics["tomato_cache_hits_total"]) / int(metrics["tomato_cache_lookups_total"])
        shown = admin(stack, "GET", "/admin/stats?hours=1").json()["cache_hit_rate"]
        return abs(shown - expected) < 0.001

    wait_for(agree)


def test_10_bar_list_cards_are_bounded():
    web = Path(__file__).parent.parent / "tomato" / "web"
    css = (web / "app.css").read_text(encoding="utf-8")
    assert re.search(r"\.barscroll\s*\{[^}]*max-height[^}]*overflow", css)
    js = (web / "app.js").read_text(encoding="utf-8")
    assert js.count("<${BarList}") == js.count('<div class="barscroll"><${BarList}') > 0
