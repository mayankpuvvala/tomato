"""Tool steps are part of the trace: what the model asked for and what it was given back, redacted."""
import json

from helpers import chat, ok, sse, trace_for, user

TOOLS = [{"type": "function", "function": {"name": "get_order", "parameters": {"type": "object"}}}]
CALL = {"name": "get_order", "arguments": {"order_id": "12345", "phone": "9876543210"}}


def ask_for_tool(stack):
    for provider in ("gemini", "groq"):
        stack.mock_set(provider=provider, tool_call=dict(CALL))


def check_call(trace):
    [call] = trace["tool_calls"]
    assert call["name"] == "get_order"
    assert "12345" in call["arguments"] and "9876543210" not in json.dumps(trace)


def test_requested_tool_is_traced(stack, key):
    ask_for_tool(stack)
    response = chat(stack, key, "where is order 12345", tools=TOOLS)
    ok(response)
    check_call(trace_for(stack, response))


def test_streamed_tool_call_is_reassembled_in_the_trace(stack, key):
    ask_for_tool(stack)
    response = chat(stack, key, "where is order 12345", tools=TOOLS, stream=True)
    assert sse(response)[1]
    check_call(trace_for(stack, response))


def test_tool_result_is_traced(stack, key):
    call = {"id": "call_1", "type": "function", "function": {"name": "get_order", "arguments": "{}"}}
    messages = [*user("where is it"), {"role": "assistant", "content": None, "tool_calls": [call]},
                {"role": "tool", "tool_call_id": "call_1", "content": '{"status": "delivered", "phone": "9876543210"}'}]
    response = chat(stack, key, messages=messages, tools=TOOLS)
    ok(response)
    [result] = trace_for(stack, response)["tool_results"]
    assert result["name"] == "get_order" and "delivered" in result["result"]
    assert "9876543210" not in result["result"]
