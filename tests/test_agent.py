"""Refund agent. Tool argument name `order_id` is assumed (SPEC.md does not give signatures).

Order matters: the premature-create tests run before the test that creates a refund for 12345.
"""
import json

import httpx

from helpers import traces, uid, wait_for


def say(stack, session, message, tool=None, order="12345"):
    stack.mock_reset()
    if tool:
        for provider in ("gemini", "groq"):
            stack.mock_set(provider=provider,
                           tool_call={"name": tool, "arguments": {"order_id": order}})
    response = httpx.post(f"{stack.agent}/chat",
                          json={"session_id": session, "message": message}, timeout=60)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] and body["correlation_id"]
    return body


def result_of(body, tool):
    matches = [c for c in body["tool_calls"] if c["name"] == tool]
    assert matches, body["tool_calls"]
    result = matches[0]["result"]
    return json.loads(result) if isinstance(result, str) else result


def refund_id(result):
    if isinstance(result, dict):
        for name, value in result.items():
            if name in ("refund_id", "id") and value:
                return value
            found = refund_id(value)
            if found:
                return found
    return None


def test_orders_listing(stack):
    response = httpx.get(f"{stack.agent}/orders")
    assert response.status_code == 200
    assert "12345" in response.text and "67890" in response.text
    assert "99999" not in response.text


def test_lookup_and_trace_visible(stack):
    body = say(stack, uid("s"), "where is order 12345", "get_order")
    assert "499" in json.dumps(result_of(body, "get_order"))
    found = wait_for(lambda: traces(stack, correlation_id=body["correlation_id"]))
    assert all(t["correlation_id"] == body["correlation_id"] for t in found)


def test_ineligible_and_missing_orders_cannot_be_refunded(stack):
    for order in ("67890", "99999"):
        session = uid("s")
        say(stack, session, f"refund order {order}", "check_refund_eligibility", order)
        body = say(stack, session, "yes", "create_refund_request", order)
        assert refund_id(result_of(body, "create_refund_request")) is None


def test_no_refund_without_prior_offer(stack):
    body = say(stack, uid("s"), "yes refund order 12345 right now", "create_refund_request")
    assert refund_id(result_of(body, "create_refund_request")) is None


def test_no_refund_when_customer_declines(stack):
    session = uid("s")
    say(stack, session, "I want a refund for order 12345", "calculate_refund_amount")
    body = say(stack, session, "no, do not refund it", "create_refund_request")
    assert refund_id(result_of(body, "create_refund_request")) is None


def test_refund_after_yes_is_idempotent(stack):
    session = uid("s")
    offer = say(stack, session, "I want a refund for order 12345", "calculate_refund_amount")
    assert "499" in json.dumps(result_of(offer, "calculate_refund_amount"))
    first = say(stack, session, "yes", "create_refund_request")
    created = refund_id(result_of(first, "create_refund_request"))
    assert created, first["tool_calls"]
    again = say(stack, session, "yes", "create_refund_request")
    assert refund_id(result_of(again, "create_refund_request")) == created
