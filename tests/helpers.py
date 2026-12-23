"""Shared helpers. Everything here follows docs/SPEC.md, not the application code."""
import json
import time
import uuid

import httpx
import openai

GEMINI = "gemini-3.1-flash-lite"
GROQ = "openai/gpt-oss-20b"
MODEL_OF = {"gemini": GEMINI, "groq": GROQ}
OTHER = {"gemini": "groq", "groq": "gemini"}
ALL_MODELS = {GEMINI, "gemini-3.5-flash-lite", GROQ, "openai/gpt-oss-120b"}
NO_CACHE = {"X-Tomato-Cache": "off"}

CB_THRESHOLD = 3
CB_COOLDOWN_S = 2
UPSTREAM_TIMEOUT_S = 2
STACK_ENV = {
    "CB_THRESHOLD": str(CB_THRESHOLD),
    "CB_COOLDOWN_S": str(CB_COOLDOWN_S),
    "UPSTREAM_TIMEOUT_S": str(UPSTREAM_TIMEOUT_S),
    "MAX_ATTEMPTS_PER_PROVIDER": "2",
}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def user(text):
    return [{"role": "user", "content": text}]


def chat(stack, key, content="hello there friend", model=GEMINI, headers=None, **extra):
    """Raw non-streaming (or fully read streaming) gateway call."""
    body = {"model": model, **extra}
    if "messages" not in body and "prompt" not in body:
        body["messages"] = user(content)
    return httpx.post(
        f"{stack.gateway}/v1/chat/completions",
        json=body,
        headers={**bearer(key), **(headers or {})},
        timeout=60,
    )


def sse(response):
    """Parse an SSE body into (list_of_json_events, saw_done)."""
    events, done = [], False
    for line in response.text.splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            done = True
        elif data:
            events.append(json.loads(data))
    return events, done


def sse_text(events):
    return "".join(
        (c.get("delta") or {}).get("content") or ""
        for e in events
        for c in e.get("choices", [])
    )


def content_of(response):
    assert response.status_code == 200, response.text
    return response.json()["choices"][0]["message"]["content"]


def assert_error(response, status, kind=None):
    assert response.status_code == status, f"{response.status_code}: {response.text}"
    error = response.json()["error"]
    assert error.get("message")
    if kind:
        assert kind in (error.get("code"), error.get("type")), error


def sdk(stack, key):
    return openai.OpenAI(api_key=key, base_url=f"{stack.gateway}/v1", max_retries=0, timeout=60)


def admin(stack, method, path, token=None, **kwargs):
    return httpx.request(
        method,
        f"{stack.control}{path}",
        headers=bearer(token or stack.admin_token),
        timeout=30,
        **kwargs,
    )


def ok(response):
    assert response.status_code in (200, 201, 202, 204), f"{response.status_code}: {response.text}"
    return response.json() if response.content else None


def as_list(body):
    """List endpoints: accept a bare list or an object wrapping one list."""
    if isinstance(body, list):
        return body
    lists = [v for v in body.values() if isinstance(v, list)]
    assert len(lists) == 1, body
    return lists[0]


def uid(prefix="t"):
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def make_team(stack, rpm=1000, **fields):
    """Team created through the control API, so id, team admin token and key are all known."""
    fields.setdefault("name", uid("team"))
    fields.setdefault("budget_inr", 5000)
    team = ok(admin(stack, "POST", "/admin/teams", json=fields))
    key = ok(admin(stack, "POST", f"/admin/teams/{team['id']}/keys", json={"rpm": rpm}))
    return {**team, "name": fields["name"], "api_key": key["api_key"], "key_id": key["id"]}


def usage(stack, team_id):
    return ok(admin(stack, "GET", f"/admin/teams/{team_id}/usage"))


def wait_for(fn, timeout=15, interval=0.2):
    """Poll until fn() is truthy (traces and usage may be written asynchronously)."""
    deadline = time.time() + timeout
    while True:
        value = fn()
        if value:
            return value
        assert time.time() < deadline, "condition not met in time"
        time.sleep(interval)


def traces(stack, **params):
    return as_list(ok(admin(stack, "GET", "/admin/traces", params=params)))


def trace_for(stack, response):
    request_id = response.headers["x-request-id"]
    return wait_for(lambda: traces(stack, request_id=request_id))[0]


def provider_calls(stack, provider=None):
    """Chat calls the mock providers received (embedding calls excluded)."""
    return [
        r
        for r in stack.mock_requests()
        if "embed" not in r["path"].lower() and (provider is None or r["provider"] == provider)
    ]


def heal(stack):
    """Clear scripted failures and close any open breaker."""
    stack.mock_reset()
    time.sleep(CB_COOLDOWN_S + 0.3)
    key = stack.new_team(rpm=100, budget_inr=5000, blocked_topics=[])
    for model in (GEMINI, GROQ):
        chat(stack, key, model=model, headers=NO_CACHE)
    stack.mock_reset()
