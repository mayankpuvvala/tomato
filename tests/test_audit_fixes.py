"""Findings of the 2026-12-25 requirements audit."""
import pytest

from helpers import NO_CACHE, chat, sse, trace_for
from tomato import cache, guardrails
from tomato.agent import orders


@pytest.mark.parametrize("question", [
    "Cancel the order I just placed", "Can I get a refund for the order I placed?",
    "Has the refund been processed for me?", "Why was the payment deducted twice for me?", "Track the order",
    "हमारा ऑर्डर कहाँ है?"])
def test_transactional_questions_are_not_cached(question):
    assert cache.eligible({}, [{"role": "user", "content": question}], 0) is None


def test_general_how_to_is_still_cached():
    assert cache.eligible({}, [{"role": "user", "content": "How do I cancel an order?"}], 0)


@pytest.mark.parametrize("text", [
    "डबल नौ आठ सात छह पांच चार तीन दो एक", "नौ आठ सात छह पांच चार तीन दो एक शून्य",
    "call double nine eight seven six five four three two one", "मेरा नंबर ९८७६५४३२१० है"])
def test_spoken_and_devanagari_numbers_are_redacted(text):
    assert "[PHONE_REDACTED]" in guardrails.redact(text)[0]


def test_a_short_count_is_not_a_phone_number():
    assert guardrails.redact("count one two three four five")[1] == 0


@pytest.mark.parametrize("stream", [False, True])
def test_tool_call_finish_reason(stack, key, stream):
    for provider in ("gemini", "groq"):
        stack.mock_set(provider=provider, tool_call={"name": "get_order", "arguments": {}})
    response = chat(stack, key, "where is it", tools=[{"type": "function", "function": {"name": "get_order"}}], stream=stream)
    assert response.status_code == 200, response.text
    choices = [c for e in sse(response)[0] for c in e["choices"]] if stream else response.json()["choices"]
    assert [c["finish_reason"] for c in choices if c["finish_reason"]] == ["tool_calls"]


def test_cache_hit_trace_names_the_model(stack, key):
    chat(stack, key, "What are your opening hours in Pune")
    second = chat(stack, key, "What are your opening hours in Pune")
    assert second.headers["x-tomato-cache"] == "hit"
    trace = trace_for(stack, second)
    assert trace["provider"] and trace["model"] == second.headers["x-tomato-model"]


def test_every_provider_rate_limited_is_429(stack, key):
    for provider in ("gemini", "groq"):
        stack.mock_set(provider=provider, fail_status=429, fail_times=-1)
    response = chat(stack, key, headers=NO_CACHE)
    stack.mock_reset()
    for provider in ("gemini", "groq"):  # close the breakers again for the tests that follow
        chat(stack, key, headers={**NO_CACHE, "X-Tomato-Chaos": f"fail-provider={provider}"})
    assert response.status_code == 429 and response.headers["retry-after"]


def test_provider_error_quoting_pii_is_redacted_everywhere(stack, key):
    for provider in ("gemini", "groq"):
        stack.mock_set(provider=provider, fail_status=400, fail_times=-1)
    response = chat(stack, key, "call 9876543210", headers=NO_CACHE)
    stack.mock_reset()
    assert response.status_code == 400 and "9876543210" not in response.text
    assert "9876543210" not in str(trace_for(stack, response))


def test_logs_hold_no_keys(stack, key):
    chat(stack, key, headers=NO_CACHE)
    for name in ("gateway", "control", "trace", "evals", "agent"):
        log = stack.log(name)
        assert key not in log and stack.admin_token not in log and stack.env["INTERNAL_API_KEY"] not in log


@pytest.mark.parametrize("reply", ["yes", "Yes, process it", "yes please process the refund", "yes, I'd like that",
                                   "Yes, I confirm the refund for order 12345"])
def test_natural_confirmations(reply):
    assert orders.confirms(reply, "12345")


@pytest.mark.parametrize("reply", ["no", "do not process it", "yes, for order 67890", "yes but wait", "is it done, yes?"])
def test_not_a_confirmation(reply):
    assert not orders.confirms(reply, "12345")
