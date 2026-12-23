"""Breaker: CB_THRESHOLD=3, CB_COOLDOWN_S=2 (see helpers.STACK_ENV)."""
import time

from helpers import CB_COOLDOWN_S, CB_THRESHOLD, NO_CACHE, chat, provider_calls


def call(stack, key):
    response = chat(stack, key, headers=NO_CACHE)
    assert response.status_code == 200, response.text
    return response.headers["x-tomato-provider"]


def trip(stack, key):
    stack.mock_set(provider="gemini", fail_status=503, fail_times=-1)
    for _ in range(CB_THRESHOLD):
        assert call(stack, key) == "groq"


def gemini_hits(stack):
    return len(provider_calls(stack, "gemini"))


def test_breaker_opens_and_stops_calling_provider(stack, key, healed):
    trip(stack, key)
    before = gemini_hits(stack)
    assert before >= CB_THRESHOLD
    for _ in range(3):
        assert call(stack, key) == "groq"
    assert gemini_hits(stack) == before


def test_half_open_success_closes(stack, key, healed):
    trip(stack, key)
    stack.mock_reset()
    assert call(stack, key) == "groq", "still open before cooldown, even though provider recovered"
    assert gemini_hits(stack) == 0
    time.sleep(CB_COOLDOWN_S + 0.5)
    assert [call(stack, key) for _ in range(3)] == ["gemini"] * 3


def test_half_open_failure_reopens(stack, key, healed):
    trip(stack, key)
    time.sleep(CB_COOLDOWN_S + 0.5)
    before = gemini_hits(stack)
    assert call(stack, key) == "groq"
    probed = gemini_hits(stack)
    assert 1 <= probed - before <= 2
    assert call(stack, key) == "groq"
    assert gemini_hits(stack) == probed


def test_one_breaker_does_not_block_the_other_provider(stack, key, healed):
    trip(stack, key)
    response = chat(stack, key, model="openai/gpt-oss-20b", headers=NO_CACHE)
    assert response.headers["x-tomato-provider"] == "groq"
    assert response.headers["x-tomato-fallback"] == "false"
