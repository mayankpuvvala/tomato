"""OpenAI-shaped errors, {"error": {"message", "type", "code"}}, for every HTTP service."""
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

_KINDS = {
    401: ("authentication_error", "invalid_token"), 403: ("permission_error", "forbidden"),
    404: ("invalid_request_error", "not_found"), 405: ("invalid_request_error", "method_not_allowed"),
    409: ("invalid_request_error", "conflict"), 429: ("rate_limit_error", "rate_limit_exceeded"),
    500: ("internal_error", "internal_error"), 502: ("upstream_error", "upstream_error"),
}


def response(status, message, headers=None):
    kind, code = _KINDS.get(status, ("invalid_request_error", "invalid_request_error"))
    return JSONResponse({"error": {"message": message, "type": kind, "code": code}}, status, headers)


async def _http(_, exc):
    return response(exc.status_code, str(exc.detail), exc.headers)


async def _invalid(_, exc):
    # field and reason only: the rejected input is never echoed back
    problems = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:5]]
    return response(422, "; ".join(problems))


async def _crash(_, exc):
    return response(500, "Internal error")


def install(app):
    app.add_exception_handler(HTTPException, _http)
    app.add_exception_handler(RequestValidationError, _invalid)
    app.add_exception_handler(Exception, _crash)
