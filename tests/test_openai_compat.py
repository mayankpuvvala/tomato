import json

import httpx
import openai
import pytest

from helpers import (ALL_MODELS, GEMINI, GROQ, NO_CACHE, assert_error, bearer, chat,
                     provider_calls, sdk, sse, sse_text, user)

TOOLS = [{
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    },
}]


@pytest.mark.parametrize("model,provider", [(GEMINI, "gemini"), (GROQ, "groq")])
def test_completion_with_sdk(stack, key, model, provider):
    raw = sdk(stack, key).chat.completions.with_raw_response.create(
        model=model, messages=user("hello there friend"), extra_headers=NO_CACHE)
    completion = raw.parse()
    assert completion.object == "chat.completion"
    assert completion.choices[0].message.role == "assistant"
    assert completion.choices[0].message.content == f"mock reply from {provider}: hello there friend"
    assert completion.choices[0].finish_reason == "stop"
    assert completion.usage.total_tokens == completion.usage.prompt_tokens + completion.usage.completion_tokens
    headers = raw.headers
    assert headers["x-request-id"]
    assert headers["x-tomato-provider"] == provider
    assert headers["x-tomato-model"] == model
    assert headers["x-tomato-cache"] in ("miss", "bypass")
    assert headers["x-tomato-fallback"] == "false"
    assert float(headers["x-tomato-overhead-ms"]) >= 0


@pytest.mark.parametrize("model,provider", [(GEMINI, "gemini"), (GROQ, "groq")])
def test_streaming_with_sdk(stack, key, model, provider):
    chunks = list(sdk(stack, key).chat.completions.create(
        model=model, messages=user("stream these words please"), stream=True, extra_headers=NO_CACHE))
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert text == f"mock reply from {provider}: stream these words please"
    assert [c.choices[0].finish_reason for c in chunks if c.choices][-1] == "stop"
    assert all(c.usage is None for c in chunks), "usage only when include_usage is set"


def test_stream_usage_chunk_and_done(stack, key):
    response = chat(stack, key, "count these words", stream=True,
                    stream_options={"include_usage": True}, headers=NO_CACHE)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events, done = sse(response)
    assert done
    usages = [e["usage"] for e in events if e.get("usage")]
    assert len(usages) == 1
    assert usages[0]["prompt_tokens"] == 3
    assert usages[0]["completion_tokens"] == len(sse_text(events).split())


def test_tool_round_trip(stack, key):
    stack.mock_set(provider="gemini", tool_call={"name": "get_weather", "arguments": {"city": "Pune"}})
    client = sdk(stack, key)
    messages = user("weather in Pune please")
    first = client.chat.completions.create(model=GEMINI, messages=messages, tools=TOOLS)
    assert first.choices[0].finish_reason == "tool_calls"
    call = first.choices[0].message.tool_calls[0]
    assert call.id and call.type == "function"
    assert call.function.name == "get_weather"
    assert json.loads(call.function.arguments) == {"city": "Pune"}
    assert "get_weather" in json.dumps(provider_calls(stack, "gemini")[-1]["body"])

    messages.append(first.choices[0].message.model_dump(exclude_none=True))
    messages.append({"role": "tool", "tool_call_id": call.id, "content": '{"temp": "warm"}'})
    second = client.chat.completions.create(model=GEMINI, messages=messages, tools=TOOLS)
    assert second.choices[0].message.content.startswith("mock reply from gemini")
    assert not second.choices[0].message.tool_calls
    assert "warm" in json.dumps(provider_calls(stack, "gemini")[-1]["body"])


@pytest.mark.parametrize("model,provider", [(GEMINI, "gemini"), (GROQ, "groq")])
def test_streamed_tool_call_deltas(stack, key, model, provider):
    stack.mock_set(provider=provider, tool_call={"name": "get_weather", "arguments": {"city": "Pune"}})
    calls, finish = {}, None
    for chunk in sdk(stack, key).chat.completions.create(
            model=model, messages=user("weather in Pune please"), tools=TOOLS, stream=True):
        if not chunk.choices:
            continue
        finish = chunk.choices[0].finish_reason or finish
        for delta in chunk.choices[0].delta.tool_calls or []:
            entry = calls.setdefault(delta.index, {"id": "", "name": "", "arguments": ""})
            entry["id"] += delta.id or ""
            if delta.function:
                entry["name"] += delta.function.name or ""
                entry["arguments"] += delta.function.arguments or ""
    assert finish == "tool_calls"
    assert list(calls) == [0]
    assert calls[0]["id"]
    assert calls[0]["name"] == "get_weather"
    assert json.loads(calls[0]["arguments"]) == {"city": "Pune"}


@pytest.mark.parametrize("model", ["auto", "gpt-4o-unknown"])
def test_unknown_model_routes_by_policy(stack, key, model):
    response = chat(stack, key, model=model, headers=NO_CACHE)
    assert response.status_code == 200, response.text
    assert response.headers["x-tomato-provider"] in ("gemini", "groq")
    assert response.headers["x-tomato-model"] in ALL_MODELS


def test_invalid_key(stack):
    with pytest.raises(openai.AuthenticationError):
        sdk(stack, "not-a-key").chat.completions.create(model=GEMINI, messages=user("hi"))
    assert_error(chat(stack, "not-a-key"), 401, "invalid_api_key")
    assert provider_calls(stack) == []


def test_invalid_request(stack, key):
    response = httpx.post(f"{stack.gateway}/v1/chat/completions", json={"model": GEMINI},
                          headers=bearer(key))
    assert_error(response, 400, "invalid_request_error")


def test_models_health_metrics(stack, key):
    ids = {m.id for m in sdk(stack, key).models.list()}
    assert ALL_MODELS <= ids
    assert httpx.get(f"{stack.gateway}/healthz").status_code == 200
    chat(stack, key)
    metrics = httpx.get(f"{stack.gateway}/metrics")
    assert metrics.status_code == 200
    for name in ("tomato_requests_total", "tomato_cache_hits_total", "tomato_cache_lookups_total",
                 "tomato_trace_dropped_total", "tomato_trace_queue_depth"):
        assert name in metrics.text
