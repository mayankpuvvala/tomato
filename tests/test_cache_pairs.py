"""The deterministic half of the cache decision on the labelled pairs, offline. scripts/cache_eval.py measures the
whole decision with real embeddings and a real model."""
import json
from pathlib import Path

import pytest

from tomato import cache

PAIRS = json.loads((Path(__file__).parent / "data" / "cache_pairs.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("stored,asked", PAIRS["different"])
def test_different_questions_are_never_an_exact_match(stored, asked):
    assert not cache.same_question(asked, stored)


@pytest.mark.parametrize("stored,asked", [
    ("How do I cancel an order?", "What are the steps to cancel an order?"),
    ("How do I cancel an order?", "How can I cancel an order?"),
    ("Do you offer gift cards?", "Are gift cards available?"),
    ("What is Tomato's refund policy?", "I want to know Tomato's refund policy"),
])
def test_framing_only_is_an_exact_match(stored, asked):
    assert cache.same_question(asked, stored)


@pytest.mark.parametrize("stored,asked", [
    ("Do you offer vegetarian options?", "Do you offer non-vegetarian options?"),
    ("What is Tomato's refund policy?", "What was Tomato's refund policy last year?"),
    ("What is the delivery fee?", "What was the previous delivery fee?"),
])
def test_shifted_questions_are_not_even_offered_to_the_model(stored, asked):
    assert not cache.may_match(asked, stored)
