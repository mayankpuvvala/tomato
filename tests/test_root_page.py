"""Opening a service's address in a browser says what it is instead of "Not Found"."""
import httpx


def test_gateway_and_agent_answer_at_the_root(stack):
    for url in (stack.gateway, stack.agent):
        response = httpx.get(url + "/")
        assert response.status_code == 200 and response.json()["status"] == "running"
