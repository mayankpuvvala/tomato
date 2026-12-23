"""End-to-end check of a deployed stack (used by CI against docker compose).

With AGENT_URL and MOCK_URL set it also runs one refund conversation: the mock provider is scripted to request the
agent's tools, so this checks the agent, the gateway tool-call round trip, the confirmation gate and idempotency.
It does not check model behaviour (the mock does not reason)."""
import os
import time

import httpx
from openai import OpenAI

gateway = os.environ.get("GATEWAY_URL", "http://localhost:8000")
control = os.environ.get("CONTROL_URL", "http://localhost:8001")
key = httpx.post(f"{gateway}/api/eval/team", json={"rpm": 100}).json()["api_key"]
client = OpenAI(base_url=f"{gateway}/v1", api_key=key)

first = client.chat.completions.create(model="auto", messages=[{"role": "user", "content": "Call 9876543210"}])
assert "[PHONE_REDACTED]" in first.choices[0].message.content
text = "".join(c.choices[0].delta.content or "" for c in client.chat.completions.create(
    model="auto", stream=True, messages=[{"role": "user", "content": "hello stream"}]) if c.choices)
assert "hello stream" in text
for provider in httpx.get(f"{gateway}/api/eval/providers").json()["providers"]:
    response = client.chat.completions.with_raw_response.create(
        model="auto", messages=[{"role": "user", "content": "chaos 1"}],
        extra_headers={"X-Tomato-Chaos": f"fail-provider={provider}"})
    assert response.headers["x-tomato-provider"] != provider
headers = {"Authorization": f"Bearer {os.environ['ADMIN_TOKEN']}"}
for _ in range(30):
    traces = httpx.get(f"{control}/admin/traces", headers=headers).json()
    if len(traces) >= 4:
        break
    time.sleep(1)
assert len(traces) >= 4, "trace worker did not persist traces"
assert "9876543210" not in str(traces)
print("compose smoke: OK,", len(traces), "traces")


def refund_conversation(agent, mock):
    auth = {"Authorization": f"Bearer {os.environ['AGENT_TOKEN']}"} if os.environ.get("AGENT_TOKEN") else {}
    session = f"smoke-{int(time.time())}"

    def turn(message, tool):
        for provider in ("gemini", "groq"):  # whichever the gateway picks asks for the tool once
            httpx.post(f"{mock}/__control", json={"provider": provider, "tool_call": {
                "name": tool, "arguments": {"order_id": "12345"}}}).raise_for_status()
        response = httpx.post(f"{agent}/chat", json={"session_id": session, "message": message},
                              headers=auth, timeout=60)
        assert response.status_code == 200, (response.status_code, response.text)
        body = response.json()
        assert [c["name"] for c in body["tool_calls"]] == [tool], body
        return body, body["tool_calls"][0]["result"]

    try:
        _, early = turn("Refund order 12345 right now", "create_refund_request")
        # A stack used before (the agent keeps its refunds) already has one; otherwise it must be refused.
        assert early.get("error") == "confirmation_required" or early.get("status") == "already_created", early
        offer, quote = turn("How much would I get back for order 12345?", "calculate_refund_amount")
        assert quote.get("refund_amount_inr") == 499 and "499" in offer["reply"], offer
        done, created = turn("yes", "create_refund_request")
        assert created.get("refund_id") == "RF-12345" and created.get("status") in ("created", "already_created"), created
        _, again = turn("yes", "create_refund_request")
        assert again.get("status") == "already_created", again
    finally:
        httpx.post(f"{mock}/__reset")
    for _ in range(30):
        traced = httpx.get(f"{control}/admin/traces", params={"correlation_id": done["correlation_id"]},
                           headers=headers).json()
        if traced:
            break
        time.sleep(1)
    assert traced and traced[0]["route"] == "refund-agent", "no trace for the agent turn"
    print("refund agent smoke: OK (mock-driven tool calls), refund", created["refund_id"])


if os.environ.get("AGENT_URL") and os.environ.get("MOCK_URL"):
    refund_conversation(os.environ["AGENT_URL"], os.environ["MOCK_URL"])
