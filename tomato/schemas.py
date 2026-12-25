"""Shapes shared between services. The gateway writes these events; the trace worker and the UI read them."""
from typing import TypedDict


class Attempt(TypedDict):
    provider: str
    model: str
    status: int  # 200, a provider error status, or 0 when skipped because its breaker was open
    error: str | None
    ms: float


class TraceEvent(TypedDict):
    request_id: str
    correlation_id: str
    team_id: int | None
    route: str
    policy: str | None
    provider: str | None
    model: str | None
    prompt_name: str | None
    prompt_version: int | None
    prompt_tokens: int
    completion_tokens: int
    cost_inr: float
    latency_ms: float
    ttft_ms: float | None
    overhead_ms: float
    cache_hit: bool
    cache: str  # hit, miss or bypass
    fallback: bool
    attempts: list[Attempt]
    status: int
    error_type: str | None
    stream: bool
    variant: str | None
    input_preview: str
    output_preview: str
    tool_calls: list[dict]
    tool_results: list[dict]
    created_at: float
