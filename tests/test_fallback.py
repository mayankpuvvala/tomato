import httpx
import pytest

from helpers import (MODEL_OF, NO_CACHE, OTHER, assert_error, chat, content_of, provider_calls,
                     sse, sse_text, trace_for)

PROVIDERS = ["gemini", "groq"]


def assert_fell_back(response, failed):
    other = OTHER[failed]
    assert content_of(response).startswith(f"mock reply from {other}")
    assert response.headers["x-tomato-provider"] == other
    assert response.headers["x-tomato-fallback"] == "true"


def test_eval_providers(stack):
    response = httpx.get(f"{stack.gateway}/api/eval/providers")
    assert response.status_code == 200
    assert set(response.json()["providers"]) == set(PROVIDERS)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_chaos_falls_back_for_that_request_only(stack, key, healed, provider):
    chaos = {**NO_CACHE, "X-Tomato-Chaos": f"fail-provider={provider}"}
    assert_fell_back(chat(stack, key, model=MODEL_OF[provider], headers=chaos), provider)
    after = chat(stack, key, model=MODEL_OF[provider], headers=NO_CACHE)
    assert after.headers["x-tomato-provider"] == provider
    assert after.headers["x-tomato-fallback"] == "false"


@pytest.mark.parametrize("provider", PROVIDERS)
def test_repeated_chaos_does_not_hurt_other_requests(stack, key, healed, provider):
    chaos = {**NO_CACHE, "X-Tomato-Chaos": f"fail-provider={provider}"}
    for _ in range(5):
        assert chat(stack, key, model=MODEL_OF[provider], headers=chaos).status_code == 200
    after = chat(stack, key, model=MODEL_OF[provider], headers=NO_CACHE)
    assert after.headers["x-tomato-provider"] == provider


@pytest.mark.parametrize("provider", PROVIDERS)
def test_chaos_on_auto_model_avoids_failed_provider(stack, key, healed, provider):
    chaos = {**NO_CACHE, "X-Tomato-Chaos": f"fail-provider={provider}"}
    response = chat(stack, key, model="auto", headers=chaos)
    assert response.status_code == 200, response.text
    assert response.headers["x-tomato-provider"] == OTHER[provider]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_chaos_streaming_falls_back_before_first_chunk(stack, key, healed, provider):
    chaos = {**NO_CACHE, "X-Tomato-Chaos": f"fail-provider={provider}"}
    response = chat(stack, key, "stream me", model=MODEL_OF[provider], headers=chaos, stream=True)
    events, done = sse(response)
    assert done and not any("error" in e for e in events)
    assert sse_text(events) == f"mock reply from {OTHER[provider]}: stream me"


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("failure", [{"fail_status": 429}, {"fail_status": 500},
                                     {"fail_status": 503}, {"delay_ms": 5000}],
                         ids=["429", "500", "503", "timeout"])
def test_real_provider_failure_falls_back(stack, key, healed, provider, failure):
    if "fail_status" in failure:
        failure = {**failure, "fail_times": -1}
    stack.mock_set(provider=provider, **failure)
    response = chat(stack, key, model=MODEL_OF[provider], headers=NO_CACHE)
    assert_fell_back(response, provider)
    assert 1 <= len(provider_calls(stack, provider)) <= 2, "MAX_ATTEMPTS_PER_PROVIDER=2"
    trace = trace_for(stack, response)
    assert trace["fallback"] is True
    tried = [a["provider"] for a in trace["attempts"]]
    assert tried[0] == provider and tried[-1] == OTHER[provider]
    assert trace["attempts"][0]["error"] or trace["attempts"][0]["status"]


def test_transient_error_is_retried_on_same_provider(stack, key, healed):
    stack.mock_set(provider="gemini", fail_status=503, fail_times=1)
    response = chat(stack, key, headers=NO_CACHE)
    assert response.status_code == 200, response.text
    assert response.headers["x-tomato-provider"] == "gemini"
    assert len(provider_calls(stack, "gemini")) == 2
    assert provider_calls(stack, "groq") == []


def test_no_fallback_header(stack, key, healed):
    stack.mock_set(provider="gemini", fail_status=500, fail_times=-1)
    response = chat(stack, key, headers={**NO_CACHE, "X-Tomato-No-Fallback": "true"})
    assert_error(response, 502, "upstream_error")
    assert provider_calls(stack, "groq") == []


@pytest.mark.parametrize("stream", [False, True])
def test_all_providers_down(stack, key, healed, stream):
    for provider in PROVIDERS:
        stack.mock_set(provider=provider, fail_status=503, fail_times=-1)
    response = chat(stack, key, headers=NO_CACHE, stream=stream)
    assert_error(response, 502, "upstream_error")


def test_no_provider_switch_after_first_chunk(stack, key, healed):
    """SPEC.md gives no mock knob for a mid-stream death; `die_after_chunks` is the proposed one."""
    stack.mock_set(provider="gemini", die_after_chunks=1)
    response = chat(stack, key, "one two three four five", headers=NO_CACHE, stream=True)
    assert response.status_code == 200
    events, done = sse(response)
    errors = [e for e in events if "error" in e]
    if done and not errors and sse_text(events) == "mock reply from gemini: one two three four five":
        pytest.skip("NOT VERIFIED: mock provider has no die_after_chunks knob")
    assert sse_text(events), "at least one chunk was delivered before the failure"
    assert len(errors) == 1 and "error" in events[-1]
    assert not done
    assert provider_calls(stack, "groq") == []
    assert "groq" not in sse_text(events)
    assert len(provider_calls(stack, "gemini")) == 1, "no retry once bytes were sent"
