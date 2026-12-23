"""Second stack with ENABLE_EVAL_HOOKS=false."""
import httpx
import pytest

from helpers import NO_CACHE, STACK_ENV, chat, make_team


@pytest.fixture(scope="module")
def locked():
    from tomato.devstack import DevStack

    with DevStack(env={**STACK_ENV, "ENABLE_EVAL_HOOKS": "false"}) as s:
        yield s


def test_eval_endpoints_are_404(locked):
    assert httpx.get(f"{locked.gateway}/api/eval/providers").status_code == 404
    response = httpx.post(f"{locked.gateway}/api/eval/team", json={"rpm": 5})
    assert response.status_code == 404
    assert "api_key" not in response.text


@pytest.mark.parametrize("provider,model", [("gemini", "gemini-3.1-flash-lite"),
                                            ("groq", "openai/gpt-oss-20b")])
def test_chaos_header_is_ignored(locked, provider, model):
    key = make_team(locked)["api_key"]
    response = chat(locked, key, model=model,
                    headers={**NO_CACHE, "X-Tomato-Chaos": f"fail-provider={provider}"})
    assert response.status_code == 200, response.text
    assert response.headers["x-tomato-provider"] == provider
    assert response.headers["x-tomato-fallback"] == "false"
