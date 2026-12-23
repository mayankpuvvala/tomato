from starlette.testclient import TestClient

from tomato import config
from tomato.control import app as control


def test_mcp_without_slash_is_not_redirected(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "t")
    seen = []

    async def fake(scope, receive, send):
        seen.append(scope["path"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    for route in control.app.routes:
        if getattr(route, "path", "") == "/mcp":
            monkeypatch.setattr(route, "app", fake)
    response = TestClient(control.app).post("/mcp", headers={"Authorization": "Bearer t"}, follow_redirects=False)
    assert response.status_code == 204 and len(seen) == 1
