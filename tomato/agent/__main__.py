import os

import uvicorn

uvicorn.run("tomato.agent.app:app", host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("AGENT_PORT") or os.environ.get("PORT") or 8002), log_level="warning")
