import json

from helpers import (GEMINI, GROQ, NO_CACHE, admin, chat, ok, provider_calls, trace_for, uid,
                     wait_for)


def msgs(marker):
    return [{"role": "system", "content": f"marker {marker}"},
            {"role": "user", "content": "{{question}}"}]


def create_two_versions(stack):
    name = uid("prompt")
    ok(admin(stack, "POST", "/admin/prompts", json={"name": name, "messages": msgs("alpha")}))
    created = ok(admin(stack, "POST", f"/admin/prompts/{name}/versions", json={"messages": msgs("beta")}))
    assert created["version"] == 2
    return name


def render(stack, key, name, **ref):
    stack.mock_reset()
    response = chat(stack, key, headers=NO_CACHE,
                    prompt={"name": name, "variables": {"question": "how to store tomatoes"}, **ref})
    assert response.status_code == 200, response.text
    return response, json.dumps(provider_calls(stack)[-1]["body"])


def test_versions_variables_and_promotion(stack, key):
    name = create_two_versions(stack)
    assert ok(admin(stack, "GET", f"/admin/prompts/{name}"))["production_version"] == 1

    response, sent = render(stack, key, name)
    assert "marker alpha" in sent and "marker beta" not in sent
    assert "how to store tomatoes" in sent and "{{" not in sent
    trace = trace_for(stack, response)
    assert trace["prompt_name"] == name and trace["prompt_version"] == 1

    assert "marker beta" in render(stack, key, name, version=2)[1]

    ok(admin(stack, "POST", f"/admin/prompts/{name}/promote", json={"version": 2}))
    assert ok(admin(stack, "GET", f"/admin/prompts/{name}"))["production_version"] == 2
    wait_for(lambda: "marker beta" in render(stack, key, name)[1], timeout=10, interval=1)


def test_eval_two_versions_by_two_models(stack):
    name = create_two_versions(stack)
    cases = [{"variables": {"question": q}, "input": q, "expected": "gemini", "match": "contains"}
             for q in ("store tomatoes", "ripen tomatoes")]
    dataset = ok(admin(stack, "POST", "/admin/datasets", json={"name": uid("ds"), "cases": cases}))
    run = ok(admin(stack, "POST", "/admin/evals", json={
        "dataset_id": dataset["id"], "prompt_name": name, "versions": [1, 2], "models": [GEMINI, GROQ]}))
    assert run["status"] == "queued"

    def finished():
        result = ok(admin(stack, "GET", f"/admin/evals/{run['id']}"))
        assert result["status"] != "failed", result
        return result["status"] == "done" and result

    summary = wait_for(finished, timeout=60, interval=0.5)["summary"]
    rows = {(r["version"], r["model"]): r for r in summary}
    assert set(rows) == {(v, m) for v in (1, 2) for m in (GEMINI, GROQ)}
    for (_, model), row in rows.items():
        # The mock reply names its provider, so only the gemini rows can match.
        assert row["accuracy"] == (1 if model == GEMINI else 0), row
        assert row["errors"] == 0
        assert row["avg_latency_ms"] > 0
        assert row["cost_inr"] > 0
    # Running an eval does not promote anything.
    assert ok(admin(stack, "GET", f"/admin/prompts/{name}"))["production_version"] == 1
