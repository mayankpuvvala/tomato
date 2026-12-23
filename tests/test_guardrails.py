import json

import pytest

from helpers import (NO_CACHE, admin, assert_error, chat, content_of, make_team, ok,
                     provider_calls, sse, trace_for, uid)

PII = {
    "phone": "9876543210",
    "email": "ravi.kumar@example.com",
    "aadhaar": "2341 2341 2346",  # passes the Verhoeff checksum
    "pan": "ABCPE1234F",
}
PLACEHOLDERS = ["[PHONE_REDACTED]", "[EMAIL_REDACTED]", "[AADHAAR_REDACTED]", "[PAN_REDACTED]"]
TEXT = "Call {phone}, mail {email}, Aadhaar {aadhaar}, PAN {pan} please".format(**PII)
RAW = [*PII.values(), PII["aadhaar"].replace(" ", "")]


def assert_clean(blob):
    for value in RAW:
        assert value not in blob, f"PII leaked: {value}"


@pytest.mark.parametrize("stream", [False, True])
def test_pii_redacted_before_provider_and_in_trace(stack, key, stream):
    response = chat(stack, key, TEXT, stream=stream)
    assert response.status_code == 200, response.text
    if stream:
        assert sse(response)[1]
    seen = json.dumps(stack.mock_requests())  # includes embedding calls
    assert_clean(seen)
    for placeholder in PLACEHOLDERS:
        assert placeholder in seen
    trace = trace_for(stack, response)
    assert_clean(json.dumps(trace))
    assert "[EMAIL_REDACTED]" in trace["input_preview"]


@pytest.mark.parametrize("phone", ["+91 9876543210", "+91-98765-43210", "098765 43210"])
def test_phone_formats(stack, key, phone):
    chat(stack, key, f"reach me on {phone} please", headers=NO_CACHE)
    seen = json.dumps(provider_calls(stack))
    assert phone not in seen and "[PHONE_REDACTED]" in seen


def test_pii_in_system_and_tool_messages(stack, key):
    messages = [
        {"role": "system", "content": f"Customer email is {PII['email']}"},
        {"role": "user", "content": "look it up"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_a", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_a", "content": f"phone {PII['phone']} PAN {PII['pan']}"},
    ]
    response = chat(stack, key, messages=messages)
    assert response.status_code == 200, response.text
    assert_clean(json.dumps(provider_calls(stack)))
    assert_clean(json.dumps(trace_for(stack, response)))


def test_pii_in_prompt_variables(stack, key):
    name = uid("pii")
    ok(admin(stack, "POST", "/admin/prompts",
             json={"name": name, "messages": [{"role": "user", "content": "Help {{who}}"}]}))
    response = chat(stack, key, prompt={"name": name, "variables": {"who": TEXT}})
    assert response.status_code == 200, response.text
    assert_clean(json.dumps(provider_calls(stack)))
    assert_clean(json.dumps(trace_for(stack, response)))


def test_pii_in_model_output_not_in_trace(stack, key):
    stack.mock_set(provider="gemini", content=TEXT)
    response = chat(stack, key, "who should I contact", headers=NO_CACHE)
    assert_clean(json.dumps(trace_for(stack, response)))


@pytest.mark.parametrize("stream", [False, True])
def test_blocked_topic(stack, stream):
    key = stack.new_team(rpm=100, budget_inr=5000, blocked_topics=["cryptocurrency"])
    response = chat(stack, key, "Tell me about CryptoCurrency investing", stream=stream)
    assert_error(response, 400, "content_blocked")
    assert provider_calls(stack) == []
    assert chat(stack, key, "Tell me about tomato farming").status_code == 200


def test_blocked_topics_are_per_team(stack, key):
    stack.new_team(rpm=100, budget_inr=5000, blocked_topics=["cryptocurrency"])
    assert chat(stack, key, "Tell me about cryptocurrency").status_code == 200


SCHEMA = {
    "type": "json_schema",
    "json_schema": {"name": "answer", "schema": {
        "type": "object", "properties": {"count": {"type": "integer"}},
        "required": ["count"], "additionalProperties": False}},
}


def structured(stack, key, replies):
    stack.mock_set(provider="gemini", contents=replies)
    return chat(stack, key, "how many", response_format=SCHEMA)


def test_schema_valid_first_time(stack, key):
    response = structured(stack, key, ['{"count": 3}'])
    assert json.loads(content_of(response)) == {"count": 3}
    assert len(provider_calls(stack)) == 1


@pytest.mark.parametrize("bad", ["not json at all", '{"count": "three"}', '{"other": 1}'])
def test_schema_repaired_once(stack, key, bad):
    response = structured(stack, key, [bad, '{"count": 3}'])
    assert json.loads(content_of(response)) == {"count": 3}
    assert len(provider_calls(stack)) == 2


def test_schema_fails_after_one_repair(stack):
    team = make_team(stack)
    response = structured(stack, team["api_key"], ["bad", "still bad", '{"count": 3}'])
    assert_error(response, 422, "schema_validation_failed")
    assert len(provider_calls(stack)) == 2
