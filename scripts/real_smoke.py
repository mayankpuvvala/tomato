"""A few calls against the REAL providers (keys from the environment). Kept small: free tiers are limited.

    python scripts/real_smoke.py [path-to-env-file]
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # replies contain the rupee sign
if len(sys.argv) > 1:  # load provider keys only; nothing is printed
    for line in Path(sys.argv[1]).read_text(encoding="utf-8", errors="ignore").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip().lower().startswith(("gemini", "groq")):
            os.environ[name.strip()] = value.strip().strip('"')

import httpx
from openai import OpenAI

from tomato.devstack import DevStack

TOOLS = [{"type": "function", "function": {"name": "get_weather", "description": "Weather for a city",
          "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
MODELS = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "openai/gpt-oss-20b", "openai/gpt-oss-120b"]


def step(name, fn):
    try:
        print(f"PASS {name}: {fn()}", flush=True)
    except Exception as exc:
        print(f"FAIL {name}: {type(exc).__name__}: {str(exc)[:300]}", flush=True)


with DevStack(mock=False) as s:
    key = s.new_team(rpm=1000)
    client = OpenAI(base_url=s.gateway + "/v1", api_key=key, max_retries=0, timeout=60)
    off = {"X-Tomato-Cache": "off", "X-Tomato-No-Fallback": "true"}
    admin = {"Authorization": f"Bearer {s.admin_token}"}

    for model in MODELS:
        def normal():
            r = client.chat.completions.create(model=model, extra_headers=off,
                                               messages=[{"role": "user", "content": "Reply with the word ready."}])
            return f"{r.choices[0].message.content!r} usage={r.usage.prompt_tokens}/{r.usage.completion_tokens}"

        def stream():
            chunks = list(client.chat.completions.create(
                model=model, stream=True, extra_headers=off, stream_options={"include_usage": True},
                messages=[{"role": "user", "content": "Count from one to five."}]))
            text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
            assert text and chunks[-1].usage, "no text or usage"
            return f"{len(chunks)} chunks, usage={chunks[-1].usage.total_tokens}"

        def tools():
            history = [{"role": "user", "content": "What is the weather in Pune? Use the tool."}]
            first = client.chat.completions.create(model=model, messages=history, tools=TOOLS, extra_headers=off)
            call = first.choices[0].message.tool_calls[0]
            history += [first.choices[0].message.model_dump(exclude_none=True),
                        {"role": "tool", "tool_call_id": call.id, "content": '{"temp_c": 29}'}]
            second = client.chat.completions.create(model=model, messages=history, tools=TOOLS, extra_headers=off)
            streamed = list(client.chat.completions.create(model=model, messages=history[:1], tools=TOOLS,
                                                           stream=True, extra_headers=off))
            assert any(c.choices and c.choices[0].delta.tool_calls for c in streamed), "no streamed tool call"
            return f"{call.function.name}({call.function.arguments}) -> {second.choices[0].message.content[:60]!r}"

        def schema():
            r = client.chat.completions.create(
                model=model, extra_headers=off,
                messages=[{"role": "user", "content": "A refund of 499 rupees was approved."}],
                response_format={"type": "json_schema", "json_schema": {"name": "r", "schema": {
                    "type": "object", "required": ["approved", "refund_amount"],
                    "properties": {"approved": {"type": "boolean"}, "refund_amount": {"type": "number"}}}}})
            return json.loads(r.choices[0].message.content)

        for name, fn in (("chat", normal), ("stream", stream), ("tools", tools), ("schema", schema)):
            step(f"{model} {name}", fn)
            time.sleep(2)

    def paraphrases():
        states, sims = [], []
        for q in ("What is Tomato's refund policy?", "How does the refund policy at Tomato work?",
                  "Explain Tomato's refund policy", "What is Tomato's delivery policy?"):
            r = client.chat.completions.with_raw_response.create(model="auto", messages=[{"role": "user", "content": q}])
            states.append(r.headers["x-tomato-cache"])
        return f"cache states {states} (expected miss, hit, hit, miss)"

    step("semantic cache", paraphrases)

    for provider in ("gemini", "groq"):
        def chaos():
            r = client.chat.completions.with_raw_response.create(
                model="auto", messages=[{"role": "user", "content": "Say hi."}],
                extra_headers={"X-Tomato-Chaos": f"fail-provider={provider}", "X-Tomato-Cache": "off"})
            assert r.headers["x-tomato-provider"] != provider
            return f"answered by {r.headers['x-tomato-provider']}"

        step(f"chaos {provider}", chaos)

    def agent():
        out = []
        for message in ("I want a refund for order 12345.", "Yes, please proceed.", "What about order 67890?"):
            r = httpx.post(s.agent + "/chat", json={"session_id": "real", "message": message}, timeout=120)
            r.raise_for_status()
            data = r.json()
            out.append(f"\n   > {message}\n   tools={[c['name'] for c in data['tool_calls']]}\n   {data['reply'][:200]}")
            time.sleep(3)
        return "".join(out)

    step("refund agent", agent)
    time.sleep(2)
    stats = httpx.get(s.control + "/admin/stats", headers=admin, timeout=20).json()
    print("stats", json.dumps({k: stats[k] for k in ("requests", "error_rate", "p50_ms", "p95_ms", "fallbacks")}))
    print("provider failures", stats["provider_failures"])
