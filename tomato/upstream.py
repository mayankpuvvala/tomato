"""Calls to providers. Gemini and Groq both expose the OpenAI wire format, so one adapter serves both;
per-provider differences live in shape_body()."""
import itertools
import json

import httpx

from . import config

_rotation = itertools.count()
PASSTHROUGH = ("messages", "tools", "tool_choice", "temperature", "top_p", "stop", "n", "seed",
               "presence_penalty", "frequency_penalty", "response_format", "parallel_tool_calls")


class UpstreamError(Exception):
    def __init__(self, status, message, retry_after=None):
        super().__init__(message)
        self.status, self.message, self.retry_after = status, message, retry_after

    @property
    def retryable(self):
        return self.status in (408, 409, 429) or self.status >= 500


def shape_body(model, body, stream, max_tokens):
    out = {k: body[k] for k in PASSTHROUGH if body.get(k) is not None}
    out["model"] = model.name
    out["max_tokens"] = max_tokens
    out.update(dict(model.extra))
    if model.provider == "gemini":
        for unsupported in ("presence_penalty", "frequency_penalty", "seed", "parallel_tool_calls"):
            out.pop(unsupported, None)
    if stream:
        out["stream"] = True
        out["stream_options"] = {"include_usage": True}
    return out


def _headers(provider):
    return {"Authorization": f"Bearer {provider.keys[next(_rotation) % len(provider.keys)]}"}


def _error(response, raw):
    try:
        data = json.loads(raw)
        data = data[0] if isinstance(data, list) else data
        message = data["error"]["message"]
    except Exception:
        message = raw.decode("utf-8", "replace")[:300]
    try:
        retry_after = float(response.headers.get("retry-after"))
    except (TypeError, ValueError):
        retry_after = None
    return UpstreamError(response.status_code, message[:500], retry_after)


def _transport(exc):
    if isinstance(exc, httpx.TimeoutException):
        return UpstreamError(408, "upstream timeout")
    return UpstreamError(503, f"upstream connection error: {type(exc).__name__}")


async def complete(client, provider, payload, timeout):
    try:
        response = await client.post(provider.base_url + "/chat/completions", json=payload,
                                     headers=_headers(provider), timeout=timeout)
    except httpx.HTTPError as exc:
        raise _transport(exc) from exc
    if response.status_code != 200:
        raise _error(response, response.content)
    try:
        data = response.json()
        data["choices"][0]["message"]
    except Exception as exc:
        raise UpstreamError(502, "malformed upstream response") from exc
    return data


class Stream:
    """An open upstream SSE stream whose first chunk has already arrived."""

    def __init__(self, response, lines, first):
        self.response, self._lines, self.first = response, lines, first

    async def chunks(self):
        yield self.first
        try:
            async for chunk in _sse(self._lines):
                yield chunk
        except httpx.HTTPError as exc:
            raise _transport(exc) from exc

    async def close(self):
        await self.response.aclose()


async def _sse(lines):
    """Yields parsed chunks; raises if the stream ends without [DONE] or carries an error event."""
    async for line in lines:
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        chunk = json.loads(data)
        if isinstance(chunk, dict) and chunk.get("error"):
            raise UpstreamError(502, str(chunk["error"].get("message", "stream error"))[:300])
        yield chunk
    raise UpstreamError(502, "upstream stream ended early")


async def open_stream(client, provider, payload, timeout):
    """Fails here (so the caller can still fall back) unless a first chunk is received."""
    request = client.build_request("POST", provider.base_url + "/chat/completions", json=payload,
                                   headers=_headers(provider), timeout=timeout)
    try:
        response = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        raise _transport(exc) from exc
    try:
        if response.status_code != 200:
            raise _error(response, await response.aread())
        lines = response.aiter_lines()
        first = await _sse(lines).__anext__()
        return Stream(response, lines, first)
    except StopAsyncIteration:
        await response.aclose()
        raise UpstreamError(502, "empty upstream stream")
    except httpx.HTTPError as exc:
        await response.aclose()
        raise _transport(exc) from exc
    except ValueError as exc:
        await response.aclose()
        raise UpstreamError(502, "malformed upstream stream") from exc
    except BaseException:
        await response.aclose()
        raise


async def embed(client, text, timeout=5.0):
    provider = config.providers().get(config.EMBEDDING_PROVIDER)
    if not provider:
        return None, 0
    payload = {"model": config.EMBEDDING_MODEL, "input": text, "dimensions": config.EMBEDDING_DIM}
    response = await client.post(provider.base_url + "/embeddings", json=payload,
                                 headers=_headers(provider), timeout=timeout)
    response.raise_for_status()
    data = response.json()
    tokens = (data.get("usage") or {}).get("prompt_tokens") or max(1, len(text) // 4)
    return data["data"][0]["embedding"], tokens
