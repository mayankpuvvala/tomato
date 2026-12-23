"""Deterministic stand-in for Gemini and Groq, for tests and load tests only. Not used in production."""
import asyncio
import hashlib
import json
import math
import os
import time
import uuid

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .cache import VERIFY_PROMPT, content_words

app = FastAPI()
PROVIDERS = ("gemini", "groq")
state = {}
log = []


def reset():
    state.clear()
    state.update({p: {"fail_status": None, "fail_times": 0, "delay_ms": int(os.environ.get("MOCK_DELAY_MS", "0")), "content": None,
                      "contents": [], "tool_call": None, "die_after_chunks": None, "verdict": None} for p in PROVIDERS})
    log.clear()


reset()


@app.post("/__control")
async def control(request: Request):
    body = await request.json()
    state[body.pop("provider")].update(body)
    return {"ok": True}


@app.post("/__reset")
async def do_reset():
    reset()
    return {"ok": True}


@app.get("/__requests")
async def requests():
    return log


def words(value):
    return max(1, len(str(value).split()))


def failure(cfg):
    if cfg["fail_status"] and cfg["fail_times"] != 0:
        cfg["fail_times"] -= cfg["fail_times"] > 0
        headers = {}
        return JSONResponse({"error": {"message": "mock failure"}}, cfg["fail_status"], headers)


@app.post("/{provider}/v1/embeddings")
async def embeddings(provider: str, request: Request):
    body = await request.json()
    log.append({"provider": provider, "path": "embeddings", "body": body})
    if response := failure(state[provider]):
        return response
    vector = [0.0] * body.get("dimensions", 768)
    for word in content_words(body["input"]) or {"empty"}:
        vector[int(hashlib.sha256(word.encode()).hexdigest()[:8], 16) % len(vector)] += 1
    norm = math.sqrt(sum(v * v for v in vector))
    return {"data": [{"embedding": [v / norm for v in vector], "index": 0}], "usage": {"prompt_tokens": words(body["input"])}}


@app.post("/{provider}/v1/chat/completions")
async def chat(provider: str, request: Request):
    cfg, body = state[provider], await request.json()
    log.append({"provider": provider, "path": "chat/completions", "body": body})
    if cfg["delay_ms"]:
        await asyncio.sleep(cfg["delay_ms"] / 1000)
    if response := failure(cfg):
        return response
    last = body["messages"][-1]
    if body["messages"][0].get("content") == VERIFY_PROMPT:  # the cache's "same answer?" check
        pair = json.loads(last["content"])
        a, b = content_words(pair["question_a"]), content_words(pair["question_b"])
        verdict = cfg["verdict"] or ("yes" if len(a & b) >= 0.6 * len(a | b) else "no")
        return {"id": "mock-verify", "object": "chat.completion", "created": int(time.time()), "model": body["model"],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": verdict}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": words(last["content"]), "completion_tokens": 1,
                          "total_tokens": words(last["content"]) + 1}}
    message = {"role": "assistant", "content": None}
    finish = "stop"
    if body.get("tools") and cfg["tool_call"] and last["role"] == "user":
        call = cfg["tool_call"]
        cfg["tool_call"] = None
        message["tool_calls"] = [{"id": "call_" + uuid.uuid4().hex[:12], "type": "function",
                                  "function": {"name": call["name"], "arguments": json.dumps(call.get("arguments", {}))
                                               if not isinstance(call.get("arguments"), str) else call["arguments"]}}]
        finish = "tool_calls"
    elif cfg["contents"]:
        message["content"] = cfg["contents"].pop(0)
    else:
        message["content"] = cfg["content"] or f"mock reply from {provider}: {last.get('content')}"
    usage = {"prompt_tokens": sum(words(m.get("content") or "") for m in body["messages"]),
             "completion_tokens": words(message["content"] or "tool")}
    usage["total_tokens"] = sum(usage.values())
    base = {"id": "mock-" + uuid.uuid4().hex[:8], "created": int(time.time()), "model": body["model"]}
    if not body.get("stream"):
        return {**base, "object": "chat.completion", "usage": usage,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}]}
    die = cfg["die_after_chunks"]

    async def events():
        def chunk(delta, reason=None):
            data = {**base, "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            return f"data: {json.dumps(data)}\n\n"

        pieces = []
        if message.get("tool_calls"):
            call = message["tool_calls"][0]
            args = call["function"]["arguments"]
            half = len(args) // 2
            pieces.append({"role": "assistant", "tool_calls": [{"index": 0, "id": call["id"], "type": "function",
                           "function": {"name": call["function"]["name"], "arguments": args[:half]}}]})
            pieces.append({"tool_calls": [{"index": 0, "function": {"arguments": args[half:]}}]})
        else:
            parts = message["content"].split(" ")
            for i, part in enumerate(parts):
                delta = {"content": part + (" " if i + 1 < len(parts) else "")}
                if i == 0:
                    delta["role"] = "assistant"
                pieces.append(delta)
        for number, delta in enumerate(pieces):
            if die is not None and number >= die:
                return  # connection ends without [DONE]
            yield chunk(delta)
            await asyncio.sleep(0.005)
        yield chunk({}, finish)
        yield f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', 'choices': [], 'usage': usage})}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


if __name__ == "__main__":
    uvicorn.run("tomato.mockprovider:app", workers=int(os.environ.get("MOCK_WORKERS", "1")), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("MOCK_PORT") or os.environ.get("PORT") or 8100), log_level="warning")
