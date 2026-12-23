"""End-to-end check of a deployed stack (used by CI against docker compose)."""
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
