import time
from concurrent.futures import ThreadPoolExecutor

import openai
import pytest

from helpers import (GEMINI, GROQ, NO_CACHE, admin, assert_error, chat, make_team, ok, sdk, sse,
                     trace_for, usage, user, wait_for)

PROMPT = " ".join(["tomato"] * 40)


def test_rpm_limit(stack):
    key = stack.new_team(rpm=3, budget_inr=5000, blocked_topics=[])
    responses = [chat(stack, key, headers=NO_CACHE) for _ in range(5)]
    assert [r.status_code for r in responses] == [200, 200, 200, 429, 429]
    assert_error(responses[-1], 429, "rate_limit_exceeded")
    assert 0 < float(responses[-1].headers["Retry-After"]) <= 60
    with pytest.raises(openai.RateLimitError):
        sdk(stack, key).chat.completions.create(model=GEMINI, messages=user("hi"))


def test_rpm_concurrent_is_exact(stack):
    key = stack.new_team(rpm=10, budget_inr=5000, blocked_topics=[])
    with ThreadPoolExecutor(30) as pool:
        codes = list(pool.map(lambda _: chat(stack, key, headers=NO_CACHE).status_code, range(30)))
    assert codes.count(200) == 10 and codes.count(429) == 20, codes


def test_rpm_is_per_key(stack):
    team = make_team(stack, rpm=1)
    second = ok(admin(stack, "POST", f"/admin/teams/{team['id']}/keys", json={"rpm": 1}))
    assert chat(stack, team["api_key"]).status_code == 200
    assert chat(stack, team["api_key"]).status_code == 429
    assert chat(stack, second["api_key"]).status_code == 200


def test_tiny_inr_budget_is_enforced(stack):
    key = stack.new_team(rpm=100, budget_inr=0.000001, blocked_topics=[])
    responses = [chat(stack, key, PROMPT, headers=NO_CACHE) for _ in range(3)]
    assert_error(responses[-1], 429, "budget_exceeded")


def test_token_budget_is_enforced(stack):
    team = make_team(stack, token_budget=100)
    responses = [chat(stack, team["api_key"], PROMPT, headers=NO_CACHE, max_tokens=60) for _ in range(4)]
    assert_error(responses[-1], 429, "budget_exceeded")
    spent = usage(stack, team["id"])
    assert spent["prompt_tokens"] + spent["completion_tokens"] <= 100


def one_request_cost(stack):
    team = make_team(stack)
    assert chat(stack, team["api_key"], PROMPT, headers=NO_CACHE, max_tokens=60).status_code == 200
    return wait_for(lambda: usage(stack, team["id"])["spent_inr"])


@pytest.mark.parametrize("stream", [False, True])
def test_50_concurrent_requests_do_not_overspend(stack, stream):
    budget = one_request_cost(stack) * 20
    team = make_team(stack, budget_inr=budget)
    stack.mock_set(provider="gemini", delay_ms=300)

    def send(_):
        return chat(stack, team["api_key"], PROMPT, headers=NO_CACHE, max_tokens=60, stream=stream)

    with ThreadPoolExecutor(50) as pool:
        responses = list(pool.map(send, range(50)))
    succeeded = [r for r in responses if r.status_code == 200]
    rejected = [r for r in responses if r.status_code != 200]
    assert 1 <= len(succeeded) <= 20
    for response in rejected:
        assert_error(response, 429, "budget_exceeded")
    time.sleep(1)
    spent = usage(stack, team["id"])
    assert spent["spent_inr"] <= budget * 1.001, spent


@pytest.mark.parametrize("model", [GEMINI, GROQ])
def test_usage_equals_provider_counts(stack, team, model):
    prompt_tokens = completion_tokens = 0
    for text in ["one two three", "four five six seven eight"]:
        response = chat(stack, team["api_key"], text, model=model, headers=NO_CACHE)
        reported = response.json()["usage"]
        assert reported["prompt_tokens"] == len(text.split())
        assert reported["completion_tokens"] == len(response.json()["choices"][0]["message"]["content"].split())
        prompt_tokens += reported["prompt_tokens"]
        completion_tokens += reported["completion_tokens"]
        trace = trace_for(stack, response)
        assert trace["prompt_tokens"] == reported["prompt_tokens"]
        assert trace["completion_tokens"] == reported["completion_tokens"]
        assert trace["cost_inr"] > 0
    spent = wait_for(lambda: (u := usage(stack, team["id"]))["requests"] >= 2 and u)
    assert spent["requests"] == 2
    assert spent["prompt_tokens"] == prompt_tokens
    assert spent["completion_tokens"] == completion_tokens
    assert spent["spent_inr"] > 0


def test_streamed_usage_counted_without_include_usage(stack, team):
    response = chat(stack, team["api_key"], "one two three", headers=NO_CACHE, stream=True)
    assert sse(response)[1]
    spent = wait_for(lambda: (u := usage(stack, team["id"]))["requests"] >= 1 and u)
    assert spent["prompt_tokens"] == 3
    assert spent["completion_tokens"] == len("mock reply from gemini: one two three".split())
