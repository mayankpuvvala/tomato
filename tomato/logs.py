"""One JSON object per log line, the same shape in every service. Never message content or credentials."""
import json
import logging
import sys
import time


class JsonLines(logging.Formatter):
    def __init__(self, service):
        super().__init__()
        self.service = service

    def format(self, record):
        line = {"ts": round(record.created, 3), "service": self.service, "level": record.levelname.lower(),
                "event": record.getMessage(), **getattr(record, "fields", {})}
        if record.exc_info:
            line["exception"] = record.exc_info[0].__name__
        return json.dumps(line, default=str)


def setup(service):
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLines(service))
    log = logging.getLogger("tomato")
    log.handlers, log.propagate = [handler], False
    log.setLevel(logging.INFO)


def request_logger(app):
    """One line per request (method, path, status, time) for the HTTP services other than the gateway."""
    log = logging.getLogger("tomato.http")

    @app.middleware("http")
    async def record(request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        if request.url.path != "/healthz":
            log.info("request", extra={"fields": {"method": request.method, "path": request.url.path,
                                                  "status": response.status_code,
                                                  "ms": round((time.perf_counter() - started) * 1000, 1)}})
        return response
