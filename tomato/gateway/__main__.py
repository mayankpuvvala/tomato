import os

import uvicorn

uvicorn.run("tomato.gateway.app:app", host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("GATEWAY_PORT") or os.environ.get("PORT") or 8000),
            workers=int(os.environ.get("WEB_CONCURRENCY") or 1), access_log=False, log_level="warning")
