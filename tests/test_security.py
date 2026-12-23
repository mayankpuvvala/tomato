"""Security fixes and QA fixes, asserted only through what a caller (or a provider) can observe."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from helpers import (GEMINI, GROQ, NO_CACHE, STACK_ENV, admin, assert_error, bearer, chat, content_of,
                     make_team, provider_calls, trace_for, uid, usage, user, wait_for)

AGENT_TOKEN = "agent-test-token-7f3a"


@pytest.fixture(scope="module")
def locked():
    """A public-deployment shaped stack: eval hooks off and AGENT_TOKEN set."""
    from tomato.devstack import DevStack

    with DevStack(env={**STACK_ENV, "ENABLE_EVAL_HOOKS": "false", "AGENT_TOKEN": AGENT_TOKEN}) as s:
        yield s


# --- caller supplied JSON schemas ----------------------------------------------------------------

@pytest.fixture
def schema_server():
    """A local server that would hand out a permissive schema, and records every hit."""
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/schema+json")
            self.end_headers()
            self.wfile.write(b'{"type": "object"}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", hits
    server.shutdown()
    server.server_close()


def with_schema(stack, key, schema, reply='{"count": 3}'):
    stack.mock_set(provider="gemini", contents=[reply, reply])
    return chat(stack, key, "how many", headers=NO_CACHE,
                response_format={"type": "json_schema", "json_schema": {"name": "a", "schema": schema}})


@pytest.mark.parametrize("shape", ["ref", "nested", "id-relative", "dynamic"])
def test_remote_ref_is_never_fetched(stack, key, schema_server, shape):
    base, hits = schema_server
    schema = {
        "ref": {"$ref": f"{base}/s.json"},
        "nested": {"type": "object", "properties": {"count": {"$ref": f"{base}/nested.json"}}},
        "id-relative": {"$id": f"{base}/root.json", "$ref": "rel.json"},
        "dynamic": {"$schema": "https://json-schema.org/draft/2020-12/schema", "$dynamicRef": f"{base}/d.json"},
    }[shape]
    response = with_schema(stack, key, schema)
    assert hits == [], f"the gateway fetched {hits}"
    assert_error(response, 422, "schema_validation_failed")


def test_file_ref_is_never_read(stack, key, tmp_path):
    target = tmp_path / "permissive.json"
    target.write_text('{"type": "object"}')
    response = with_schema(stack, key, {"$ref": target.as_uri()})
    # had the file been read, the reply would have validated and the call would be a 200
    assert_error(response, 422, "schema_validation_failed")


def test_local_defs_ref_still_works(stack, key):
    schema = {"$defs": {"n": {"type": "integer"}}, "type": "object",
              "properties": {"count": {"$ref": "#/$defs/n"}}, "required": ["count"]}
    assert json.loads(content_of(with_schema(stack, key, schema))) == {"count": 3}
    assert_error(with_schema(stack, key, schema, '{"count": "three"}'), 422, "schema_validation_failed")


EVIL = "^(a|a?)+$"
EVIL_REPLY = json.dumps({"s": "a" * 5000 + "!", "a" * 5000 + "!": 1})


@pytest.mark.parametrize("schema", [
    {"type": "object", "properties": {"s": {"type": "string", "pattern": EVIL}}},
    {"type": "object", "patternProperties": {EVIL: {"type": "integer"}}, "additionalProperties": False},
    {"type": "object", "$defs": {"s": {"pattern": EVIL}}, "properties": {"s": {"$ref": "#/$defs/s"}}},
    {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
     "properties": {"s": {"$ref": "#/$defs/s"}}, "$defs": {"s": {"pattern": EVIL}}},
    {"$ref": "#/default", "default": {"type": "object", "properties": {"s": {"pattern": EVIL}}}},
], ids=["pattern", "patternProperties", "in-defs", "with-$schema", "smuggled"])
def test_catastrophic_regex_cannot_stall_the_gateway(stack, key, schema):
    started = time.perf_counter()
    response = with_schema(stack, key, schema, EVIL_REPLY)
    assert time.perf_counter() - started < 5
    assert response.status_code in (200, 422), response.text


@pytest.mark.parametrize("schema", [
    {"type": "object", "properties": {"s": {"pattern": "("}}},
    {"type": "object", "properties": {"s": {"pattern": "a" * 600}}},
    {"$schema": "https://json-schema.org/draft/2020-12/schema", "$dynamicAnchor": "meta", "properties":
     {"s": {"$ref": "https://json-schema.org/draft/2020-12/schema"}, "t": {"pattern": "a"}}},
    {"type": "object", "properties": {"s": {"$schema": "http://json-schema.org/draft-07/schema#", "pattern": "a"}}},
    {"type": "object", "patternProperties": {"^c": {}}, "unevaluatedProperties": False},
], ids=["broken", "too-long", "metaschema-ref", "nested-$schema", "unevaluated"])
def test_unsupported_schema_is_refused_before_any_provider_call(stack, key, schema):
    assert_error(with_schema(stack, key, schema), 400, "invalid_schema")
    assert provider_calls(stack) == []


@pytest.mark.parametrize("name", ["pattern", "patternProperties"])
def test_property_named_like_a_regex_keyword_works(stack, key, name):
    schema = {"type": "object", "properties": {name: {"type": "string"}}, "required": [name]}
    reply = json.dumps({name: "striped"})
    assert json.loads(content_of(with_schema(stack, key, schema, reply))) == {name: "striped"}


# --- body size -----------------------------------------------------------------------------------

BIG = json.dumps({"model": GEMINI, "name": "x", "messages": user("a" * 1_100_000)}).encode()


@pytest.mark.parametrize("service,path", [("gateway", "/v1/chat/completions"), ("gateway", "/api/eval/team"),
                                          ("control", "/admin/teams"), ("control", "/admin/prompts")])
def test_oversized_body_is_413_without_a_token(stack, service, path):
    response = httpx.post(getattr(stack, service) + path, content=BIG,
                          headers={"content-type": "application/json"}, timeout=30)
    assert response.status_code == 413, response.text
    assert provider_calls(stack) == []


@pytest.mark.parametrize("service,path", [("gateway", "/v1/chat/completions"), ("control", "/admin/teams")])
def test_oversized_chunked_body_is_413(stack, service, path):
    """No Content-Length: the limit has to count what actually arrives."""
    chunks = (BIG[i:i + 65536] for i in range(0, len(BIG), 65536))
    response = httpx.post(getattr(stack, service) + path, content=chunks,
                          headers={"content-type": "application/json"}, timeout=30)
    assert response.status_code == 413, response.text


@pytest.mark.parametrize("service,path", [("gateway", "/v1/chat/completions"), ("control", "/admin/teams")])
def test_body_under_the_limit_still_reaches_auth(stack, service, path):
    body = json.dumps({"model": GEMINI, "name": "x", "messages": user("a" * 900_000)}).encode()
    response = httpx.post(getattr(stack, service) + path, content=body,
                          headers={"content-type": "application/json"}, timeout=30)
    assert response.status_code == 401, response.text


# --- max_tokens and n ----------------------------------------------------------------------------

@pytest.mark.parametrize("field", ["max_tokens", "max_completion_tokens"])
@pytest.mark.parametrize("stream", [False, True])
def test_max_tokens_is_clamped_before_the_provider(stack, key, field, stream):
    response = chat(stack, key, headers=NO_CACHE, stream=stream, **{field: 50_000})
    assert response.status_code == 200, response.text
    sent = provider_calls(stack)[0]["body"]
    assert sent["max_tokens"] == 4096
    assert sent.get("max_completion_tokens", 0) <= 4096


def test_n_is_limited(stack, key):
    response = chat(stack, key, headers=NO_CACHE, n=8)
    assert response.status_code == 200, response.text
    assert provider_calls(stack)[0]["body"]["n"] == 4
    stack.mock_reset()
    assert_error(chat(stack, key, headers=NO_CACHE, n=1000), 400)
    assert provider_calls(stack) == []


# --- attempts ended by the gateway's own timeout -------------------------------------------------

# gemini-3.1-flash-lite, 100 output tokens at USD 1.50/M and 85 INR/USD
TIMED_OUT_GEMINI_INR = 100 * 1.50 * 85 / 1_000_000


@pytest.mark.parametrize("stream", [False, True])
def test_timed_out_attempt_is_charged_even_when_the_fallback_answers(stack, healed, stream):
    team = make_team(stack)
    stack.mock_set(provider="gemini", delay_ms=4000)
    response = chat(stack, team["api_key"], headers=NO_CACHE, max_tokens=100, stream=stream)
    assert response.status_code == 200, response.text
    assert response.headers["x-tomato-provider"] == "groq"
    # the groq answer alone costs about 0.0003 INR; anything this large is the abandoned gemini attempt
    wait_for(lambda: usage(stack, team["id"])["spent_inr"] >= TIMED_OUT_GEMINI_INR)


def test_timed_out_attempts_are_charged_when_every_provider_times_out(stack, healed):
    team = make_team(stack)
    for provider in ("gemini", "groq"):
        stack.mock_set(provider=provider, delay_ms=4000)
    response = chat(stack, team["api_key"], headers=NO_CACHE, max_tokens=100)
    assert_error(response, 502, "upstream_error")
    spent = wait_for(lambda: usage(stack, team["id"])["spent_inr"])
    assert spent >= TIMED_OUT_GEMINI_INR
    assert trace_for(stack, response)["cost_inr"] == pytest.approx(spent, abs=2e-6)


def test_refused_attempt_is_not_charged(stack, healed):
    team = make_team(stack)
    for provider in ("gemini", "groq"):
        stack.mock_set(provider=provider, fail_status=500, fail_times=-1)
    assert_error(chat(stack, team["api_key"], headers=NO_CACHE, max_tokens=100), 502, "upstream_error")
    assert usage(stack, team["id"])["spent_inr"] == 0


# --- exposed surface -----------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
@pytest.mark.parametrize("service", ["gateway", "control", "agent"])
def test_api_docs_are_404(stack, service, path):
    assert httpx.get(getattr(stack, service) + path).status_code == 404


def test_metrics_needs_the_admin_token_when_hooks_are_off(locked):
    url = f"{locked.gateway}/metrics"
    team = make_team(locked)
    for headers in ({}, bearer("wrong"), bearer(team["api_key"]), bearer(team.get("admin_token", "nope"))):
        response = httpx.get(url, headers=headers)
        assert response.status_code == 401, response.text
        assert "tomato_requests_total" not in response.text
    response = httpx.get(url, headers=bearer(locked.admin_token))
    assert response.status_code == 200 and "tomato_requests_total" in response.text


# --- refund agent token --------------------------------------------------------------------------

@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": AGENT_TOKEN},
                                     {"Authorization": f"Bearer {AGENT_TOKEN}x"}],
                         ids=["none", "wrong", "no-scheme", "longer"])
def test_agent_rejects_callers_without_the_token(locked, headers):
    locked.mock_reset()
    chat_response = httpx.post(f"{locked.agent}/chat", headers=headers,
                               json={"session_id": uid("s"), "message": "where is order 12345"})
    orders = httpx.get(f"{locked.agent}/orders", headers=headers)
    assert chat_response.status_code == 401, chat_response.text
    assert orders.status_code == 401, orders.text
    assert "12345" not in orders.text
    assert provider_calls(locked) == [], "an unauthorised caller spent model budget"


def test_agent_accepts_the_token(locked):
    locked.mock_reset()
    headers = bearer(AGENT_TOKEN)
    response = httpx.post(f"{locked.agent}/chat", headers=headers,
                          json={"session_id": uid("s"), "message": "hello"}, timeout=60)
    assert response.status_code == 200, response.text
    assert "12345" in httpx.get(f"{locked.agent}/orders", headers=headers).text


# --- unicode PII bypasses ------------------------------------------------------------------------

ZW = "\u200b"
FULLWIDTH = str.maketrans("0123456789", "".join(chr(0xFF10 + i) for i in range(10)))
TELUGU = str.maketrans("0123456789", "".join(chr(0x0C66 + i) for i in range(10)))
PHONE = "9876543210"

BYPASSES = {
    "zero-width-phone": (ZW.join(PHONE), "PHONE"),
    "zero-width-joiner-phone": ("98765\u200d\u2060\ufeff43210", "PHONE"),
    "zero-width-email": (f"ravi{ZW}.kumar@exam{ZW}ple.com", "EMAIL"),
    "fullwidth-phone": (PHONE.translate(FULLWIDTH), "PHONE"),
    "telugu-phone": (PHONE.translate(TELUGU), "PHONE"),
    "fullwidth-aadhaar": ("2341 2341 2346".translate(FULLWIDTH), "AADHAAR"),
    "telugu-aadhaar": ("2341 2341 2346".translate(TELUGU), "AADHAAR"),
    "fullwidth-at": ("ravi.kumar\uff20example.com", "EMAIL"),
    "bracket-at-dot": ("ravi.kumar [at] example [dot] com", "EMAIL"),
    "paren-AT-DOT": ("ravi.kumar(AT)example(DOT)com", "EMAIL"),
}


@pytest.mark.parametrize("name", BYPASSES)
def test_unicode_pii_is_redacted(stack, key, name):
    raw, label = BYPASSES[name]
    response = chat(stack, key, f"contact me: {raw} thanks", headers=NO_CACHE)
    assert response.status_code == 200, response.text
    seen = provider_calls(stack)[0]["body"]["messages"][-1]["content"]
    assert seen == f"contact me: [{label}_REDACTED] thanks"
    assert raw not in json.dumps(trace_for(stack, response), ensure_ascii=False)


def test_redaction_leaves_surrounding_unicode_alone(stack, key):
    text = f"\u0c28\u0c2e\u0c38\u0c4d\u0c15\u0c3e\u0c30\u0c02 {ZW.join(PHONE)} \uff21\uff22"
    assert chat(stack, key, text, headers=NO_CACHE).status_code == 200
    seen = provider_calls(stack)[0]["body"]["messages"][-1]["content"]
    assert seen == "\u0c28\u0c2e\u0c38\u0c4d\u0c15\u0c3e\u0c30\u0c02 [PHONE_REDACTED] \uff21\uff22"


# --- blocked topics ------------------------------------------------------------------------------

@pytest.mark.parametrize("topic,text", [
    ("gambling", "where can I place  a   bet tonight"),
    ("stock tips", "give me stock  tips"),
    ("stock tips", "give me stock \n\t tips"),
    ("stock tips", "give me stock\u00a0\u00a0tips"),
    ("stock tips", f"give me st{ZW}ock  tips"),
], ids=["builtin-term", "double", "newline-tab", "nbsp", "zero-width"])
def test_blocked_topic_with_irregular_spacing(stack, topic, text):
    key = stack.new_team(rpm=100, budget_inr=5000, blocked_topics=[topic])
    assert_error(chat(stack, key, text, headers=NO_CACHE), 400, "content_blocked")
    assert provider_calls(stack) == []
