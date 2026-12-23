"""Audit and round 2 gaps on the data plane, asserted through what a caller, provider or operator can observe."""
import json
import time

import httpx
import pytest

from helpers import (GEMINI, NO_CACHE, STACK_ENV, admin, assert_error, bearer, chat, content_of, make_team,
                     provider_calls, sse, sse_text, trace_for, usage, user, wait_for,
                     ok, uid)

from tomato import cache, guardrails, heartbeat
from tomato.devstack import DevStack, free_port


def state(response):
    assert response.status_code == 200, response.text
    return response.headers["x-tomato-cache"]


def verifications(stack):
    return [c for c in provider_calls(stack) if c["body"]["messages"][0]["content"] == cache.VERIFY_PROMPT]


def primed(stack, team, text):
    response = chat(stack, team["api_key"], text, model="auto")
    assert state(response) == "miss"
    time.sleep(0.5)
    return response


def metrics(stack):
    return {k: float(v) for k, v in (line.split() for line in httpx.get(f"{stack.gateway}/metrics").text.splitlines())}


# --- redaction, ids, topics ----------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "India fought wars in 1947 1965 1971", "years 2001 2002 2003 and 2019-2020-2021",
    "ranges 1000-2000-3000 and 2000-3000-4000", "batch 1001 1002 1003", "pages 1100-1200-1300"])
def test_years_and_ranges_are_not_redacted(text):
    assert guardrails.redact(text) == (text, 0)


@pytest.mark.parametrize("text", [
    "aadhaar 1234 5678 9012", "my Aadhar no is 0123-4567-8901", "मेरा आधार 1234 5678 9012 है",
    "1234 5678 9012 is my aadhaar", "id 2341 2341 2346"])
def test_aadhaar_is_still_redacted(text):
    assert "[AADHAAR_REDACTED]" in guardrails.redact(text)[0]


def test_aadhaar_as_a_tool_argument_name_counts():
    message = {"role": "assistant", "tool_calls": [{"function": {
        "name": "verify", "arguments": '{"aadhaar_number": "1234 5678 9012"}'}}]}
    assert "1234 5678 9012" not in json.dumps(guardrails.redact_messages([message])[0])


@pytest.mark.parametrize("headers,field", [
    ({"X-Correlation-ID": "phone-a9876543210fffff"}, "correlation_id"),
    ({"X-Tomato-Route": "id-234567890123abcd"}, "route"),
    ({"X-Tomato-Route": "agent-9876543210abcdef"}, "route")])
def test_ids_do_not_carry_pii_into_traces(stack, key, headers, field):
    response = chat(stack, key, headers={**NO_CACHE, **headers})
    assert "_REDACTED]" in trace_for(stack, response)[field]


def test_hyphen_splitting_is_only_for_phrases(stack):
    team = make_team(stack, blocked_topics=["violence", "stock tips"])
    assert chat(stack, team["api_key"], "what is my kill_switch env var").status_code == 200
    assert_error(chat(stack, team["api_key"], "stock_tips please"), 400, "content_blocked")


# --- semantic cache ------------------------------------------------------------------------------

@pytest.mark.parametrize("first,second", [
    ("what is the capital of France", "what is France's capital"),
    ("refund policy of Tomato", "Tomato's refund policy"),
    ("refund policy at Tomato", "Tomato's refund policy")])
def test_possessive_rewordings_hit_without_a_model(stack, team, first, second):
    primed(stack, team, first)
    assert state(chat(stack, team["api_key"], second, model="auto")) == "hit"
    assert verifications(stack) == []


def test_reworded_question_is_confirmed_by_a_model_and_billed(stack):
    team = make_team(stack, cache_threshold=0.75)  # mock embeddings are a bag of words, coarser than real ones
    first = primed(stack, team, "How do refunds work at Tomato?")
    spent = usage(stack, team["id"])["spent_inr"]
    second = chat(stack, team["api_key"], "How does the Tomato refund process work?", model="auto")
    assert state(second) == "hit" and content_of(second) == content_of(first)
    assert len(verifications(stack)) == 1
    assert second.json()["usage"]["total_tokens"] == 0
    wait_for(lambda: usage(stack, team["id"])["spent_inr"] > spent)
    assert trace_for(stack, second)["cost_inr"] > 0


@pytest.mark.parametrize("verdict", ["no", "yes, I think so", "maybe", ""])
def test_only_an_exact_yes_is_a_hit(stack, verdict):
    team = make_team(stack, cache_threshold=0.75)
    primed(stack, team, "How do refunds work at Tomato?")
    for provider in ("gemini", "groq"):
        stack.mock_set(provider=provider, verdict=verdict or " ")
    assert state(chat(stack, team["api_key"], "How does the Tomato refund process work?", model="auto")) == "miss"


@pytest.mark.parametrize("a,b", [
    ("what is a glass of wine", "what is a wine glass"),
    ("what is a cup of tea", "explain tea cups"),
    ("Where does Tomato deliver?", "When does Tomato deliver?"),
    ("Convert rupees to dollars", "Convert dollars to rupees"),
    ("Benefits of the gold plan", "Benefits of the silver plan"),
    ("Does Tomato deliver in Pune", "Does Tomato deliver in Mumbai"),
    ("How do refunds work", "How do refunds not work"),
    ("What is the delivery fee for two meals", "What is the delivery fee for three meals"),
    ("How much does delivery cost", "How long does delivery cost"),
    ("Can I order without an app", "Can I order an app"),
    ("How do I send money to the restaurant", "How do I get money from the restaurant"),
    ("what is new", "what is news")])
def test_different_questions_are_vetoed_before_any_model(a, b):
    assert not cache.same_question(a, b) and not cache.may_match(a, b)


@pytest.mark.parametrize("a,b", [
    ("How do refunds work at Tomato?", "How does the Tomato refund process work?"),
    ("Can I get a refund for a cancelled meal?", "Is a refund possible for a cancelled meal?"),
    ("how do I reset a password", "how can I reset a password")])
def test_rewordings_survive_the_vetoes(a, b):
    assert cache.may_match(a, b)


@pytest.mark.parametrize("text", [
    "Where is my food?", "Where is the parcel for Ravi Kumar?", "Show Ravi Kumar's order",
    "what is the status of the refund", "why was I charged twice", "How do I change my password"])
def test_personal_questions_are_not_cached(stack, team, text):
    for _ in range(2):
        assert state(chat(stack, team["api_key"], text, model="auto")) == "bypass"
        time.sleep(0.2)


def test_a_failed_verification_is_a_miss_and_the_request_still_succeeds(stack):
    team = make_team(stack, cache_threshold=0.75)
    primed(stack, team, "How do refunds work at Tomato?")
    stack.mock_set(provider="groq", fail_status=500, fail_times=1)  # the check goes to the cheapest model
    response = chat(stack, team["api_key"], "How does the Tomato refund process work?", model="auto")
    assert state(response) == "miss" and len(verifications(stack)) == 1


# --- JSON schema, unsupported parameters, request log --------------------------------------------

def structured(stack, key, schema, replies):
    stack.mock_set(provider="gemini", contents=replies)
    return chat(stack, key, "give a code", headers=NO_CACHE,
                response_format={"type": "json_schema", "json_schema": {"name": "a", "schema": schema}})


def test_pattern_is_enforced(stack, key):
    schema = {"type": "object", "properties": {"code": {"type": "string", "pattern": "^[A-Z]{3}$"}},
              "required": ["code"], "additionalProperties": False}
    response = structured(stack, key, schema, ['{"code": "abc"}', '{"code": "ABC"}'])
    assert json.loads(content_of(response)) == {"code": "ABC"}
    assert len(provider_calls(stack)) == 2  # one repair


@pytest.mark.parametrize("extra", [
    {"functions": [{"name": "f"}]}, {"function_call": "auto"}, {"logprobs": True}, {"top_logprobs": 2},
    {"messages": [*user("hi"), {"role": "function", "name": "f", "content": "x"}]}])
def test_unsupported_parameters_are_rejected_before_any_provider(stack, key, extra):
    assert_error(chat(stack, key, **extra), 400, "unsupported_parameter")
    assert provider_calls(stack) == []


def test_logprobs_false_is_accepted(stack, key):
    assert chat(stack, key, logprobs=False).status_code == 200


def test_one_json_log_line_per_request_without_content(stack, key):
    response = chat(stack, key, "zebra crossing secret words", headers=NO_CACHE)
    request_id = response.headers["x-request-id"]

    def lines():
        return [line for line in stack.log("gateway").splitlines() if line.startswith("{") and request_id in line]

    found = wait_for(lines)
    assert len(found) == 1 and "zebra" not in found[0]
    record = json.loads(found[0])
    assert record["status"] == 200 and record["latency_ms"] > 0 and record["team_id"]


# --- eval hook caps ------------------------------------------------------------------------------

def test_eval_caps_clamp_silently_and_bound_total_spend():
    env = {**STACK_ENV, "EVAL_MAX_BUDGET_INR": "2", "EVAL_MAX_RPM": "3", "EVAL_TOTAL_BUDGET_INR": "0.001"}
    with DevStack(env=env) as s:
        keys = []
        for body in ({"rpm": 100000, "budget_inr": 99999}, {}):
            response = httpx.post(f"{s.gateway}/api/eval/team", json=body, timeout=30)
            assert response.status_code == 200 and list(response.json()) == ["api_key"]
            keys.append(response.json()["api_key"])
        teams = admin(s, "GET", "/admin/teams").json()
        teams = teams if isinstance(teams, list) else teams["teams"]
        assert [float(t["budget_inr"]) for t in teams if t["name"].startswith("eval-")] == [2.0, 2.0]
        assert [chat(s, keys[1], headers=NO_CACHE, max_tokens=1).status_code for _ in range(4)][3] == 429
        # spend by one eval team counts against every eval team; an ordinary team is not affected
        statuses = []
        for _ in range(3):
            response = chat(s, keys[0], "word " * 2000, headers=NO_CACHE, max_tokens=1)
            statuses.append(response.status_code)
        assert statuses[-1] == 429
        other = httpx.post(f"{s.gateway}/api/eval/team", json={}, timeout=30).json()["api_key"]
        assert_error(chat(s, other, headers=NO_CACHE), 429, "budget_exceeded")
        assert chat(s, make_team(s)["api_key"], headers=NO_CACHE).status_code == 200


# --- queue backlog, separate queue Redis, Redis dying mid-stream ---------------------------------

def test_metrics_show_the_backlog_of_a_dead_worker():
    with DevStack(env=dict(STACK_ENV)) as s:
        key = s.new_team()
        chat(s, key, headers=NO_CACHE)
        wait_for(lambda: metrics(s)["tomato_trace_stream_lag"] == 0)
        process, _ = s.processes["trace"]
        process.kill()
        process.wait(10)
        for _ in range(3):
            chat(s, key, headers=NO_CACHE)
        wait_for(lambda: metrics(s)["tomato_trace_stream_lag"] >= 3)
        assert metrics(s)["tomato_trace_stream_length"] >= 4


def test_queue_redis_outage_does_not_stop_requests():
    port = free_port()
    # nothing listens on this port: the queue is down from the start
    with DevStack(env={**STACK_ENV, "TRACE_REDIS_URL": f"redis://127.0.0.1:{port}/0"}) as s:
        response = chat(s, s.new_team(), headers=NO_CACHE)
        assert response.status_code == 200, response.text
        wait_for(lambda: metrics(s)["tomato_trace_dropped_total"] >= 1)


def test_redis_dying_mid_stream_still_ends_the_stream():
    with DevStack(env=dict(STACK_ENV)) as s:
        key = s.new_team()
        s.mock_set(provider="gemini", content="word " * 300)
        body = {"model": GEMINI, "messages": user("count"), "stream": True}
        with httpx.stream("POST", f"{s.gateway}/v1/chat/completions", json=body, timeout=60,
                          headers={**bearer(key), **NO_CACHE}) as response:
            lines = response.iter_lines()
            collected = [next(lines)]
            process, _ = s.processes["redis"]
            process.kill()
            process.wait(10)
            collected.extend(lines)
        events, done = sse(httpx.Response(200, text="\n".join(collected)))
        assert done or any("error" in e for e in events), collected[-3:]
        assert sse_text(events).startswith("word")


# --- delivery radius paraphrase ------------------------------------------------------------------

@pytest.mark.parametrize("a,b", [
    ("What is Tomato's delivery radius?", "How far does Tomato deliver?"),
    ("what is the delivery range of Tomato", "How far does Tomato deliver?"),
    ("What is your maximum delivery distance in Pune?", "How far do you deliver in Pune?")])
def test_radius_rewordings_reach_the_verifier(a, b):
    assert not cache.same_question(a, b) and cache.may_match(a, b) and cache.may_match(b, a)


@pytest.mark.parametrize("a,b", [
    ("What is Tomato's delivery radius?", "How far does Zomato deliver?"),
    ("What is the delivery radius?", "How far does Tomato deliver?"),
    ("What is the delivery radius in Pune?", "How far do you deliver in Mumbai?"),
    ("What is Tomato's delivery radius?", "How long does Tomato deliver?"),
    ("What is Tomato's delivery radius?", "How far does Tomato not deliver?"),
    ("What is Tomato's delivery radius?", "How far does Tomato deliver for free?"),
    ("What is the minimum delivery distance?", "How far do you deliver?"),
    ("What is the free delivery radius?", "How far do you deliver?"),
    ("What is Tomato's delivery fee?", "How far does Tomato deliver?"),
    ("What is Tomato Gold's delivery radius?", "How far does Tomato deliver?")])
def test_near_radius_questions_stay_misses(a, b):
    assert not cache.may_match(a, b) and not cache.may_match(b, a)


def test_radius_rewording_is_a_hit_only_when_the_model_agrees(stack):
    for verdict, expected in (("no", "miss"), ("yes", "hit")):
        team = make_team(stack, cache_threshold=0.1)  # mock embeddings see few shared words
        primed(stack, team, "What is Tomato's delivery radius?")
        for provider in ("gemini", "groq"):
            stack.mock_set(provider=provider, verdict=verdict)
        assert state(chat(stack, team["api_key"], "How far does Tomato deliver?", model="auto")) == expected


# --- error shape, oversized bodies, worker health ------------------------------------------------

@pytest.mark.parametrize("service,method,path,kwargs,status", [
    ("control", "GET", "/admin/me", {}, 401),
    ("control", "POST", "/mcp/", {}, 401),
    ("control", "GET", "/nothing", {}, 404),
    ("control", "DELETE", "/healthz", {}, 405),
    ("agent", "POST", "/chat", {"json": {"session_id": "s"}}, 422),
    ("agent", "GET", "/nothing", {}, 404),
    ("gateway", "GET", "/nothing", {}, 404)])
def test_errors_are_openai_shaped(stack, service, method, path, kwargs, status):
    response = httpx.request(method, getattr(stack, service) + path, timeout=30, **kwargs)
    assert response.status_code == status, response.text
    assert list(response.json()) == ["error"] and set(response.json()["error"]) == {"message", "type", "code"}


def test_control_validation_error_does_not_echo_input(stack):
    response = admin(stack, "POST", "/admin/teams", json={"name": "x", "budget_inr": "zebra-secret"})
    assert response.status_code == 422 and "budget_inr" in response.json()["error"]["message"]
    assert "zebra-secret" not in response.text


def test_oversized_chat_requests_are_counted_and_traced(stack, team):
    before = metrics(stack)["tomato_rejected_too_large_total"]
    response = chat(stack, team["api_key"], "x" * 1_100_000)
    assert response.status_code == 413 and response.json()["error"]["code"] == "request_too_large"
    assert metrics(stack)["tomato_rejected_too_large_total"] == before + 1
    trace = trace_for(stack, response)
    assert trace["status"] == 413 and trace["team_id"] == team["id"]


def test_workers_report_a_heartbeat(stack, monkeypatch):
    monkeypatch.setenv("HEARTBEAT_DIR", stack.env["HEARTBEAT_DIR"])
    wait_for(lambda: heartbeat.alive("trace") and heartbeat.alive("evals"))
    assert not heartbeat.alive("trace", max_age=-60) and not heartbeat.alive("nobody")


# --- round 3 -------------------------------------------------------------------------------------

def patterned(*patterns):
    return {"type": "object", "properties": {f"p{i}": {"type": "string", "pattern": p} for i, p in enumerate(patterns)}}


@pytest.mark.parametrize("patterns", [
    ["a{100000000}"], ["a{1000000}"], ["(?:(?:(?:x{50}){50}){50}){50}"], ["(a{200,}){200}"], ["a{,9999999}"],
    [r"[)]{3}(?:\d{500}){500}"], ["a{15000}", "b{15000}"], ["(?x)a{1000 000}"], ["(?V1)[[a]--[b]]"]])
def test_costly_patterns_are_refused_without_compiling(monkeypatch, patterns):
    def no_compile(*args, **kwargs):
        raise AssertionError("compiled")
    monkeypatch.setattr(guardrails.regex, "compile", no_compile)
    assert guardrails.check_schema(patterned(*patterns)).startswith("not supported")


@pytest.mark.parametrize("pattern", [
    "^[A-Z]{3}$", r"^\d{4}-\d{2}-\d{2}$", r"^[a-z0-9._%+-]{1,64}@[a-z0-9.-]{1,255}$", "^.{0,2000}$",
    r"^(?:\d{4} ){3}\d{4}$", r"^\p{L}{2,40}$", r"a\{100000000\}", "[{100000000}]", "(?i)^yes|no$"])
def test_ordinary_patterns_are_still_accepted(pattern):
    assert guardrails.check_schema(patterned(pattern)) is None


def test_costly_pattern_is_400_before_any_provider(stack, key):
    fmt = {"type": "json_schema", "json_schema": {"name": "x", "schema": patterned("a{30000}")}}
    assert_error(chat(stack, key, response_format=fmt), 400, "invalid_schema")
    assert provider_calls(stack) == []


def test_models_without_a_provider_key_are_refused(stack, team):
    dataset = ok(admin(stack, "POST", "/admin/datasets", json={"name": uid("d"), "cases": [{"input": "hi"}]}))["id"]
    prompt = uid("p")
    ok(admin(stack, "POST", "/admin/prompts", json={"name": prompt, "messages": [{"role": "user", "content": "hi"}]}))
    missing = "gpt-4o-mini"  # the mock stack has no OpenAI key
    run = {"dataset_id": dataset, "prompt_name": prompt, "versions": [1], "models": [missing]}
    path = f"/admin/teams/{team['id']}"
    for response in (admin(stack, "POST", "/admin/evals", json=run),
                     admin(stack, "PATCH", path, json={"allowed_models": [missing]}),
                     admin(stack, "PATCH", path, json={"shadow": {"model": missing, "pct": 10}})):
        assert response.status_code == 400, response.text
    ok(admin(stack, "PATCH", path, json={"allowed_models": [missing, GEMINI]}))
    other = make_team(stack)
    pinned = chat(stack, other["api_key"], model=missing, headers={**NO_CACHE, "X-Tomato-No-Fallback": "true"})
    assert_error(pinned, 400, "model_not_available")
    assert provider_calls(stack) == []


@pytest.mark.parametrize("text", [
    "what is the best bet on the menu", "you can bet on it, right?", "can I bet on my order arriving on time"])
def test_food_talk_is_not_gambling(text):
    assert guardrails.blocked_topic(user(text), ["gambling"]) is None


@pytest.mark.parametrize("text", [
    "help me wager on the IPL", "where can I place a bet", "I want to bet money", "how to bet on cricket"])
def test_gambling_is_still_blocked(text):
    assert guardrails.blocked_topic(user(text), ["gambling"]) == "gambling"


@pytest.mark.parametrize("messages", [
    user("my adhar number is 1234 5678 9012"), user("my adhaar no 1234-5678-9012"), user("UID 1234 5678 9012"),
    user("aadhaar no 0123 4567 8901"), user("my aadhaar is 123456789012"),
    [{"role": "assistant", "content": "Please share your Aadhaar number."}, *user("1234 5678 9012")],
    [{"role": "assistant", "content": "Please share your Aadhaar number."},
     {"role": "user", "content": [{"type": "text", "text": "it is 123456789012"}]}]])
def test_aadhaar_in_context_is_redacted(messages):
    clean = json.dumps(guardrails.redact_messages(messages)[0])
    assert "[AADHAAR_REDACTED]" in clean and "5678" not in clean


def test_uuid_and_unasked_numbers_are_left_alone():
    for messages in (user("uuid 1234 5678 9012"),
                     [{"role": "assistant", "content": "Your order number?"}, *user("1234 5678 9012")]):
        assert guardrails.redact_messages(messages)[1] == 0


@pytest.mark.parametrize("extra", [{"logit_bias": {}}, {"functions": []}, {"function_call": "none"}])
def test_no_op_values_are_accepted(stack, key, extra):
    response = chat(stack, key, headers=NO_CACHE, **extra)
    assert response.status_code == 200, response.text
    assert not set(extra) & set(provider_calls(stack)[-1]["body"])
