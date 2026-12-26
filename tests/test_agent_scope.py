"""The refund agent refuses off-topic messages without calling a model."""
import httpx
import pytest

from helpers import provider_calls, uid
from tomato.agent import scope

OFF_TOPIC = ["What is the capital of France?", "Write me a poem about the sea", "Solve 2+2 for me",
             "Tell me a joke", "hello", "Who won the match yesterday?"]
ON_TOPIC = ["where is order 12345", "I want my money back", "My food never arrived", "the paneer was spoiled",
            "What is in the box?", "12345", "मेरा ऑर्डर कहाँ है", "mera paisa wapas karo", "I have a problem"]
FOLLOW_UPS = ["yes", "no thanks", "why?", "how long will it take?", "ok go ahead", "हाँ"]


@pytest.mark.parametrize("message", OFF_TOPIC)
def test_off_topic_is_refused(message):
    assert not scope.in_scope(message, False) and not scope.in_scope(message, True)


@pytest.mark.parametrize("message", ON_TOPIC)
def test_order_talk_is_allowed(message):
    assert scope.in_scope(message, False)


@pytest.mark.parametrize("message", FOLLOW_UPS)
def test_follow_ups_need_a_conversation(message):
    assert scope.in_scope(message, True) and not scope.in_scope(message, False)


def test_off_topic_spends_no_tokens(stack):
    stack.mock_reset()
    response = httpx.post(f"{stack.agent}/chat", timeout=60,
                          json={"session_id": uid("s"), "message": "What is the capital of France?"})
    assert response.status_code == 200 and response.json()["reply"] == scope.REFUSAL
    assert provider_calls(stack) == [], "an off-topic message reached a model"
