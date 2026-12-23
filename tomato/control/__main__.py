import os

import uvicorn

uvicorn.run("tomato.control.app:app", host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("CONTROL_PORT") or os.environ.get("PORT") or 8001), log_level="warning")
