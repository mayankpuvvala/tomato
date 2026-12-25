"""Calls to providers. Gemini and Groq both expose the OpenAI wire format, so one adapter serves both;
per-provider differences live in shape_body()."""
import asyncio
import itertools
import json

import httpx

from . import config

_rotation = itertools.count()
PASSTHROUGH = ("messages", "tools", "tool_choice", "temperature", "top_p", "stop", "n", "seed",
               "presence_penalty", "frequency_penalty", "response_format", "parallel_tool_calls")


class UpstreamError(Exception):
    def __init__(self, status, message, retry_after=None, billable=False):
        super().__init__(message)
        self.status, self.message, self.retry_after = status, message, retry_after
        self.billable = billable  # we gave up waiting: the provider may still have done (and charged) the work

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
    out["messages"] = [_tool_history(m, model.provider) for m in out["messages"]]
    if stream:
        out["stream"] = True
        out["stream_options"] = {"include_usage": True}
    return out


# Problems of one key (bad, out of credit, no access to the model, throttled), not of the provider.
KEY_ERRORS = (401, 402, 403, 404, 429)


def _key_order(provider):
    start = next(_rotation) % len(provider.keys)
    return provider.keys[start:] + provider.keys[:start]


async def _send(client, provider, path, payload, timeout, stream=False):
    """POSTs with each key in turn while the failure is specific to the key."""
    keys = _key_order(provider)
    for position, key in enumerate(keys):
        request = client.build_request("POST", provider.base_url + path, json=payload,
                                       headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
        response = await client.send(request, stream=stream)
        if response.status_code not in KEY_ERRORS or position == len(keys) - 1:
            return response
        await response.aclose()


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
        sent = not isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout))
        return UpstreamError(408, "upstream timeout", billable=sent)
    return UpstreamError(503, f"upstream connection error: {type(exc).__name__}")


async def complete(client, provider, payload, timeout):
    try:
        response = await _send(client, provider, "/chat/completions", payload, timeout)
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


def _tool_history(message, provider):
    """Gemini 3 wants its thought signature back with each earlier tool call; other providers reject the field.
    A history that started on another provider has none, so Gemini's documented placeholder is sent."""
    if not message.get("tool_calls"):
        return message
    calls = []
    for call in message["tool_calls"]:
        call = dict(call)
        if provider == "gemini":
            call.setdefault("extra_content", {"google": {"thought_signature": "skip_thought_signature_validator"}})
        else:
            call.pop("extra_content", None)
        calls.append(call)
    return {**message, "tool_calls": calls}


class Stream:
    """An open upstream SSE stream that has already produced something the client can see."""

    def __init__(self, response, lines, first):
        self.response, self._lines, self.first = response, lines, first  # first: the chunks read so far
        self._done = False

    async def chunks(self):
        for chunk in self.first:
            yield chunk
        try:
            async for chunk in _sse(self._lines):
                yield chunk
            self._done = True
        except httpx.HTTPError as exc:
            raise _transport(exc) from exc

    async def close(self):
        if self._done:
            # Read the end of the response after [DONE]; otherwise the connection is closed instead of
            # going back to the pool, and every stream pays for a new TCP (and TLS) handshake.
            try:
                await asyncio.wait_for(self._drain(), 0.5)
            except Exception:
                pass
        await self.response.aclose()

    async def _drain(self):
        async for _ in self._lines:
            pass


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


def _visible(chunk):
    choices = chunk.get("choices")
    if not choices:
        return True
    return any(c.get("finish_reason") or any((c.get("delta") or {}).get(k) for k in ("content", "tool_calls", "refusal"))
               for c in choices)


async def open_stream(client, provider, payload, timeout):
    """Fails here (so the caller can still fall back) unless a first chunk is received."""
    try:
        response = await _send(client, provider, "/chat/completions", payload, timeout, stream=True)
    except httpx.HTTPError as exc:
        raise _transport(exc) from exc
    try:
        if response.status_code != 200:
            raise _error(response, await response.aread())
        lines = response.aiter_lines()
        # Read until there is something to show: a provider that dies after only announcing the role can still
        # be replaced without the client noticing.
        first = []
        async for chunk in _sse(lines):
            first.append(chunk)
            if _visible(chunk):
                break
        if not first:
            raise UpstreamError(502, "empty upstream stream")
        return Stream(response, lines, first)
    except httpx.HTTPError as exc:
        await response.aclose()
        raise _transport(exc) from exc
    except ValueError as exc:
        await response.aclose()
        raise UpstreamError(502, "malformed upstream stream") from exc
    except BaseException:
        await response.aclose()
        raise


async def embed(client, text, timeout=5.0, providers=None):
    provider = (providers or config.providers()).get(config.EMBEDDING_PROVIDER)
    if not provider:
        return None, 0
    payload = {"model": config.EMBEDDING_MODEL, "input": text, "dimensions": config.EMBEDDING_DIM}
    response = await _send(client, provider, "/embeddings", payload, timeout)
    response.raise_for_status()
    data = response.json()
    tokens = (data.get("usage") or {}).get("prompt_tokens") or max(1, len(text) // 4)
    return data["data"][0]["embedding"], tokens
