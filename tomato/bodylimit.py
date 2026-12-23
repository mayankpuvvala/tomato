"""Refuse oversized request bodies before the framework reads them (FastAPI parses the body before auth runs)."""
import json
import logging

log = logging.getLogger("tomato.bodylimit")
MAX_BODY_BYTES = 1_000_000
TOO_LARGE = json.dumps({"error": {"message": "Request body is too large", "type": "invalid_request_error",
                                  "code": "request_too_large"}}).encode()


class BodyLimit:
    def __init__(self, app, limit=MAX_BODY_BYTES, on_reject=None):
        """on_reject(scope) lets the service record a refusal; it returns extra response headers."""
        self.app, self.limit, self.on_reject = app, limit, on_reject

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        chunks, size, more = [], 0, True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return None
            chunks.append(message.get("body", b""))
            size += len(chunks[-1])
            if size > self.limit:
                return await self._reject(scope, send)
            more = message.get("more_body", False)
        body, sent = b"".join(chunks), False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)

    async def _reject(self, scope, send):
        headers = {}
        if self.on_reject:
            try:
                headers = await self.on_reject(scope)
            except Exception:  # recording must never turn a 413 into a 500
                log.exception("could not record an oversized request")
        headers = [(b"content-type", b"application/json"),
                   *((name.encode(), value.encode()) for name, value in headers.items())]
        await send({"type": "http.response.start", "status": 413, "headers": headers})
        await send({"type": "http.response.body", "body": TOO_LARGE})
