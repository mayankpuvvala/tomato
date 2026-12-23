"""Semantic cache. Mock embeddings are a bag of content words, so reordering = paraphrase."""
import re
import time

import httpx
import pytest

from helpers import (admin, chat, content_of, make_team, ok, provider_calls, sse, sse_text,
                     trace_for, uid)

QUESTION = "What is the delivery policy for fresh tomatoes in Pune?"
PARAPHRASE = "For fresh tomatoes in Pune, what is the delivery policy?"
LONG = ("Explain the complete benefits of the {tier} membership plan including free delivery "
        "discounts priority support early access festival offers and recipes")


def send(stack, team, text, **extra):
    response = chat(stack, team["api_key"], text, **extra)
    assert response.status_code == 200, response.text
    return response


def state(response):
    return response.headers["x-tomato-cache"]


def prime(stack, team, text, **extra):
    """Send once, then give an asynchronous cache write time to land."""
    first = send(stack, team, text, **extra)
    assert state(first) == "miss"
    time.sleep(0.5)
    return first


def metric(stack, name):
    text = httpx.get(f"{stack.gateway}/metrics").text
    return sum(float(v) for v in re.findall(rf"^{name}(?:\{{[^}}]*\}})? (\S+)$", text, re.M))


def test_paraphrase_hit(stack, team):
    first = prime(stack, team, QUESTION)
    hits, calls = metric(stack, "tomato_cache_hits_total"), len(provider_calls(stack))
    second = send(stack, team, PARAPHRASE)
    assert state(second) == "hit"
    assert content_of(second) == content_of(first)
    assert len(provider_calls(stack)) == calls
    assert metric(stack, "tomato_cache_hits_total") == hits + 1
    assert trace_for(stack, second)["cache_hit"] is True


def test_cache_hit_can_be_streamed(stack, team):
    first = prime(stack, team, QUESTION)
    second = send(stack, team, QUESTION, stream=True)
    assert state(second) == "hit"
    events, done = sse(second)
    assert done and sse_text(events) == content_of(first)


def test_cross_team_isolation(stack, team):
    other = make_team(stack)
    prime(stack, team, QUESTION)
    assert state(send(stack, other, QUESTION)) == "miss"


def test_prompt_version_isolation(stack, team):
    name = uid("cacheprompt")
    messages = lambda style: [{"role": "system", "content": f"Answer in a {style} style."},
                              {"role": "user", "content": "{{question}}"}]
    ok(admin(stack, "POST", "/admin/prompts", json={"name": name, "messages": messages("formal")}))
    ok(admin(stack, "POST", f"/admin/prompts/{name}/versions", json={"messages": messages("casual")}))
    ref = lambda v: {"name": name, "variables": {"question": QUESTION}, "version": v}
    prime(stack, team, None, prompt=ref(1))
    assert state(send(stack, team, None, prompt=ref(1))) == "hit"
    assert state(send(stack, team, None, prompt=ref(2))) == "miss"


def test_ttl_expiry(stack):
    team = make_team(stack, cache_ttl_s=2)
    prime(stack, team, QUESTION)
    assert state(send(stack, team, QUESTION)) == "hit"
    time.sleep(3)
    assert state(send(stack, team, QUESTION)) == "miss"


@pytest.mark.parametrize("a,b", [
    ("Where is order 12345 now", "Where is order 67890 now"),
    ("Describe the recipe in box 12345", "Describe the recipe in box 67890"),
])
def test_different_numbers_never_hit(stack, team, a, b):
    send(stack, team, a)
    time.sleep(0.5)
    second = send(stack, team, b)
    assert state(second) != "hit"
    assert content_of(second).endswith(b)


@pytest.mark.parametrize("threshold", [None, 0.8], ids=["default", "loose"])
def test_one_word_substitution_never_hits(stack, threshold):
    team = make_team(stack, **({} if threshold is None else {"cache_threshold": threshold}))
    prime(stack, team, LONG.format(tier="gold"))
    second = send(stack, team, LONG.format(tier="silver"))
    assert state(second) != "hit"
    assert "silver" in content_of(second)


TOOLS = [{"type": "function", "function": {"name": "noop", "parameters": {"type": "object"}}}]


@pytest.mark.parametrize("text,extra", [
    (QUESTION, {"tools": TOOLS}),
    (QUESTION, {"temperature": 0.9}),
    (QUESTION, {"messages": [{"role": "user", "content": "hello"},
                             {"role": "assistant", "content": "hi"},
                             {"role": "user", "content": QUESTION}]}),
    ("How long does 25 kg of tomatoes stay fresh", {}),
    ("Where is my order", {}),
    ("Explain my refund", {}),
    ("Write to jane@example.com about tomatoes", {}),
    ("What is the price of tomatoes today", {}),
], ids=["tools", "temperature", "multi-turn", "digits", "my-order", "my-refund", "pii", "time"])
def test_ineligible_requests_bypass(stack, team, text, extra):
    send(stack, team, text, **extra)
    time.sleep(0.3)
    assert state(send(stack, team, text, **extra)) == "bypass"
    assert len(provider_calls(stack)) == 2


def test_cache_off_header_and_team_setting(stack, team):
    prime(stack, team, QUESTION)
    assert state(send(stack, team, QUESTION, headers={"X-Tomato-Cache": "off"})) == "bypass"
    disabled = make_team(stack, cache_enabled=False)
    send(stack, disabled, QUESTION)
    assert state(send(stack, disabled, QUESTION)) == "bypass"
