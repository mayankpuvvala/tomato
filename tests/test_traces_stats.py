from helpers import (GEMINI, NO_CACHE, admin, chat, make_team, ok, trace_for, traces, uid,
                     wait_for)

FIELDS = ["request_id", "correlation_id", "team_id", "route", "policy", "provider", "model",
          "prompt_name", "prompt_version", "prompt_tokens", "completion_tokens", "cost_inr",
          "latency_ms", "ttft_ms", "overhead_ms", "cache_hit", "fallback", "attempts", "status",
          "error_type", "stream", "input_preview", "output_preview", "created_at"]


def test_trace_fields_and_filters(stack, team):
    correlation = uid("corr")
    response = chat(stack, team["api_key"], "trace this request",
                    headers={**NO_CACHE, "X-Correlation-ID": correlation})
    trace = trace_for(stack, response)
    assert set(FIELDS) <= set(trace), set(FIELDS) - set(trace)
    assert trace["request_id"] == response.headers["x-request-id"]
    assert trace["correlation_id"] == correlation
    assert trace["team_id"] == team["id"]
    assert (trace["provider"], trace["model"]) == ("gemini", GEMINI)
    assert trace["stream"] is False and trace["fallback"] is False and trace["cache_hit"] is False
    assert trace["latency_ms"] >= 0 and trace["overhead_ms"] >= 0
    assert "trace this request" in trace["input_preview"]
    assert "mock reply" in trace["output_preview"]
    assert len(trace["attempts"]) == 1
    for params in ({"correlation_id": correlation}, {"team_id": team["id"]}):
        found = traces(stack, **params)
        assert [t["request_id"] for t in found] == [trace["request_id"]]


def test_stream_trace(stack, team):
    response = chat(stack, team["api_key"], "stream trace", headers=NO_CACHE, stream=True)
    trace = trace_for(stack, response)
    assert trace["stream"] is True
    assert trace["ttft_ms"] is not None and trace["ttft_ms"] <= trace["latency_ms"]


def test_rejected_request_is_traced(stack):
    team = make_team(stack, blocked_topics=["cryptocurrency"])
    chat(stack, team["api_key"], "cryptocurrency advice")
    found = wait_for(lambda: traces(stack, team_id=team["id"]))
    assert found[0]["error_type"] == "content_blocked"


def test_traces_limit(stack, team):
    for _ in range(3):
        chat(stack, team["api_key"], headers=NO_CACHE)
    wait_for(lambda: len(traces(stack, team_id=team["id"])) == 3)
    assert len(traces(stack, team_id=team["id"], limit=2)) == 2


def test_stats(stack, team):
    def stats():
        return ok(admin(stack, "GET", "/admin/stats", params={"hours": 24}))

    before = stats()
    for _ in range(3):
        chat(stack, team["api_key"], headers=NO_CACHE)
    after = wait_for(lambda: (s := stats())["requests"] >= before["requests"] + 3 and s)
    assert 0 <= after["error_rate"] <= 1
    assert 0 <= after["cache_hit_rate"] <= 1
    assert 0 <= after["p50_ms"] <= after["p95_ms"]
    assert {"errors", "fallbacks", "provider_failures", "ab"} <= set(after)
    spend = {row["team"]: row["cost_inr"] for row in after["spend_by_team"]}
    assert spend.get(team["name"], 0) > 0, spend
