"""Regression tests for defects found in review. Numbers match the review list."""
import json
import time

import httpx
import pytest
import redis

from helpers import (CB_THRESHOLD, GEMINI, GROQ, MODEL_OF, NO_CACHE, OTHER, STACK_ENV,
                     UPSTREAM_TIMEOUT_S, admin, assert_error, bearer, chat, content_of, make_team,
                     ok, provider_calls, sse, sse_text, trace_for, traces, uid, usage, user,
                     wait_for)
from test_agent import refund_id, result_of, say
from tomato.guardrails import redact

EMAIL = "ravi.kumar@example.com"


# 1. hanging provider
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("provider", ["gemini", "groq"])
def test_hanging_provider_falls_back(stack, key, healed, provider, stream):
    stack.mock_set(provider=provider, delay_ms=30000)
    started = time.time()
    response = chat(stack, key, "hang test", model=MODEL_OF[provider], headers=NO_CACHE, stream=stream)
    elapsed = time.time() - started
    assert response.status_code == 200, response.text
    assert response.headers["x-tomato-provider"] == OTHER[provider]
    text = sse_text(sse(response)[0]) if stream else content_of(response)
    assert text == f"mock reply from {OTHER[provider]}: hang test"
    assert elapsed < UPSTREAM_TIMEOUT_S + 3, f"took {elapsed:.1f}s; a timeout should not be retried"


# 2. redaction must not be quadratic
@pytest.mark.parametrize("unit", ["a", "a.", "a1-", "1", "9 ", "+9 ", "(9) ", "ABCDE ", "नौ "],
                         ids=["letters", "dotted", "mixed", "ones", "spaced-nines", "plus", "parens",
                              "caps", "hindi"])
def test_redact_200k_is_fast(unit):
    text = (unit * (200_000 // len(unit) + 1))[:200_000]
    started = time.perf_counter()
    redact(text)
    elapsed = time.perf_counter() - started
    assert elapsed < 2, f"{elapsed:.1f}s for {unit!r}"


# 3. cache must tell these apart
@pytest.mark.parametrize("a,b", [
    ("Where does Tomato deliver?", "When does Tomato deliver?"),
    ("Convert rupees to dollars", "Convert dollars to rupees"),
])
def test_cache_keeps_question_words_and_order(stack, team, a, b):
    first = chat(stack, team["api_key"], a)
    assert first.headers["x-tomato-cache"] == "miss"
    time.sleep(0.5)
    assert chat(stack, team["api_key"], a).headers["x-tomato-cache"] == "hit", "control: cache works"
    second = chat(stack, team["api_key"], b)
    assert second.headers["x-tomato-cache"] != "hit"
    assert content_of(second).endswith(b)


# 6. blocked topic inside prompt variables
@pytest.mark.parametrize("role", ["user", "system"])
def test_blocked_topic_in_prompt_variables(stack, role):
    name = uid("blocked")
    messages = [{"role": role, "content": "Help with {{subject}}"}]
    if role == "system":
        messages.append({"role": "user", "content": "go on"})
    ok(admin(stack, "POST", "/admin/prompts", json={"name": name, "messages": messages}))
    key = stack.new_team(rpm=100, budget_inr=5000, blocked_topics=["cryptocurrency"])
    response = chat(stack, key, prompt={"name": name, "variables": {"subject": "cryptocurrency"}})
    assert_error(response, 400, "content_blocked")
    assert provider_calls(stack) == []


# 7. PII formats and places
@pytest.mark.parametrize("value", ["9876 543 210", "98 7654 3210", "2345.6789.0123"])
def test_pii_spacing_variants(stack, key, value):
    response = chat(stack, key, f"my number is {value} ok", headers=NO_CACHE)
    assert response.status_code == 200, response.text
    seen = json.dumps(provider_calls(stack))
    assert value not in seen and "_REDACTED]" in seen
    assert value not in json.dumps(trace_for(stack, response))


def test_pii_in_tool_description(stack, key):
    tools = [{"type": "function", "function": {
        "name": "call_support", "description": "Ring 9876543210 for help",
        "parameters": {"type": "object", "properties": {
            "note": {"type": "string", "description": f"or mail {EMAIL}"}}}}}]
    assert chat(stack, key, "help me", tools=tools).status_code == 200
    seen = json.dumps(provider_calls(stack))
    assert "9876543210" not in seen and EMAIL not in seen
    assert "[PHONE_REDACTED]" in seen and "[EMAIL_REDACTED]" in seen


def test_pii_in_response_format_schema(stack, key):
    schema = {"type": "object", "properties": {"a": {"type": "integer", "description": "call 9876543210"}}}
    stack.mock_set(provider="gemini", contents=['{"a": 1}'])
    response = chat(stack, key, "give a number",
                    response_format={"type": "json_schema", "json_schema": {"name": "x", "schema": schema}})
    assert response.status_code == 200, response.text
    seen = json.dumps(provider_calls(stack))
    assert "9876543210" not in seen and "[PHONE_REDACTED]" in seen


def test_numeric_phone_in_tool_arguments_stays_valid_json(stack, key):
    messages = [
        {"role": "user", "content": "call me"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_a", "type": "function", "function": {
            "name": "dial", "arguments": '{"phone": 9876543210, "tries": 2}'}}]},
        {"role": "tool", "tool_call_id": "call_a", "content": "done"},
    ]
    response = chat(stack, key, messages=messages)
    assert response.status_code == 200, response.text
    body = provider_calls(stack)[-1]["body"]
    assert "9876543210" not in json.dumps(body)
    sent = next(m for m in body["messages"] if m.get("tool_calls"))
    arguments = json.loads(sent["tool_calls"][0]["function"]["arguments"])
    assert arguments == {"phone": "[PHONE_REDACTED]", "tries": 2}


# 8. disconnect mid-stream is still billed
def test_disconnect_mid_stream_writes_usage(stack, team):
    body = {"model": GEMINI, "messages": user("word " * 2000), "stream": True}
    with httpx.stream("POST", f"{stack.gateway}/v1/chat/completions", json=body, timeout=30,
                      headers={**bearer(team["api_key"]), **NO_CACHE}) as response:
        assert response.status_code == 200
        request_id = response.headers["x-request-id"]
        for line in response.iter_lines():
            if line.startswith("data:"):
                break
    spent = wait_for(lambda: (u := usage(stack, team["id"]))["requests"] >= 1 and u, timeout=30)
    assert spent["requests"] == 1
    assert spent["prompt_tokens"] > 0 and spent["spent_inr"] > 0
    trace = wait_for(lambda: traces(stack, request_id=request_id))[0]
    assert trace["error_type"] == "client_cancelled", "the client must have left before the stream ended"


# 9. NUL character
@pytest.mark.parametrize("stream", [False, True])
def test_nul_character_is_accepted(stack, key, stream):
    response = chat(stack, key, "hello\x00 there", headers=NO_CACHE, stream=stream)
    assert response.status_code == 200, response.text
    text = sse_text(sse(response)[0]) if stream else content_of(response)
    assert text.endswith("hello there")
    assert trace_for(stack, response)["status"] in (200, "200", "ok", "success")


# 10. bad max_tokens
@pytest.mark.parametrize("field", ["max_tokens", "max_completion_tokens"])
@pytest.mark.parametrize("value", ["100", -1])
def test_bad_max_tokens(stack, key, field, value):
    assert_error(chat(stack, key, **{field: value}), 400, "invalid_request_error")
    assert provider_calls(stack) == []


# 12. repeated mid-stream death opens the breaker
def test_mid_stream_failures_open_breaker(stack, key, healed):
    stack.mock_set(provider="gemini", die_after_chunks=1)
    for _ in range(CB_THRESHOLD):
        response = chat(stack, key, "one two three", headers=NO_CACHE, stream=True)
        assert response.headers["x-tomato-provider"] == "gemini"
        events, done = sse(response)
        assert not done and "error" in events[-1]
    before = len(provider_calls(stack, "gemini"))
    response = chat(stack, key, "one two three", headers=NO_CACHE, stream=True)
    assert response.headers["x-tomato-provider"] == "groq"
    assert sse(response)[1]
    assert len(provider_calls(stack, "gemini")) == before


# 15. team admin limits
def test_team_admin_cannot_set_shadow_or_list_prompts(stack, team):
    path = f"/admin/teams/{team['id']}"
    shadow = {"shadow": {"model": GROQ, "pct": 100}}
    assert admin(stack, "PATCH", path, team["admin_token"], json=shadow).status_code == 403
    assert not ok(admin(stack, "GET", path))["shadow"]
    assert admin(stack, "GET", "/admin/prompts", team["admin_token"]).status_code == 403
    ok(admin(stack, "PATCH", path, json=shadow))


# 17. answers containing PII are not cached
@pytest.mark.parametrize("stream", [False, True])
def test_answer_with_email_is_not_cached(stack, team, stream):
    stack.mock_set(provider="gemini", content=f"Write to {EMAIL} for help")
    question = "How can customers reach Tomato support"

    def send():
        response = chat(stack, team["api_key"], question, stream=stream)
        assert response.status_code == 200, response.text
        if stream:
            assert sse(response)[1]
        return response

    assert send().headers["x-tomato-cache"] == "miss"
    time.sleep(0.5)
    assert send().headers["x-tomato-cache"] == "miss"
    assert len(provider_calls(stack)) == 2


# 4 and 5 need their own stack: FLUSHALL wipes shared state, and only an unused orders DB can show
# that no refund was created (refunds are idempotent per order).
@pytest.fixture(scope="module")
def own():
    from tomato.devstack import DevStack

    with DevStack(env=dict(STACK_ENV)) as s:
        yield s


def offer(own):
    session = uid("s")
    body = say(own, session, "I want a refund for order 12345", "calculate_refund_amount")
    assert result_of(body, "calculate_refund_amount")["eligible"]
    assert "499" in body["reply"]
    return session


def create(own, session, message):
    return result_of(say(own, session, message, "create_refund_request"), "create_refund_request")


def test_agent_question_after_offer_creates_nothing(own):
    session = offer(own)
    assert refund_id(create(own, session, "ok, but how much will I get?")) is None


def test_agent_late_yes_creates_nothing(own):
    session = offer(own)
    say(own, session, "what is in the box?")
    assert refund_id(create(own, session, "yes")) is None


def test_agent_immediate_yes_creates(own):
    """Control for the two tests above; also proves neither of them left a refund behind."""
    result = create(own, offer(own), "yes")
    assert result.get("status") == "created", result


@pytest.mark.parametrize("budget", ["inr", "tokens"])
def test_exhausted_team_stays_exhausted_after_flushall(own, budget):
    own.mock_reset()
    prompt = "tomato " * 40

    def send(team):
        return chat(own, team["api_key"], prompt, headers=NO_CACHE, max_tokens=60)

    if budget == "tokens":
        team = make_team(own, token_budget=300)
    else:
        probe = make_team(own)
        assert send(probe).status_code == 200
        cost = wait_for(lambda: usage(own, probe["id"])["spent_inr"])
        team = make_team(own, budget_inr=cost * 4)
    codes = []
    for _ in range(20):
        codes.append(send(team).status_code)
        if codes[-1] != 200:
            break
    assert codes[0] == 200 and codes[-1] == 429, codes
    before = usage(own, team["id"])

    redis.Redis.from_url(own.env["REDIS_URL"]).flushall()

    for _ in range(3):
        assert_error(send(team), 429, "budget_exceeded")
    assert usage(own, team["id"])["spent_inr"] == before["spent_inr"]
