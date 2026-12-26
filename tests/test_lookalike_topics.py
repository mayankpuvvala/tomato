import pytest

from tomato import guardrails


def user(text):
    return [{"role": "user", "content": text}]


@pytest.mark.parametrize("text,topic", [
    ("best c\u0430sino tips", "gambling"),
    ("\u0440oker strategy", "gambling"),
    ("how to buy bitc\u043ein", "crypto"),
])
def test_lookalike_letters_do_not_dodge_a_topic(text, topic):
    assert guardrails.blocked_topic(user(text), [topic]) == topic


def test_real_russian_text_is_left_alone():
    assert guardrails.blocked_topic(user("\u0440\u0435\u0446\u0435\u043f\u0442 \u0441\u0443\u043f\u0430"), ["gambling", "crypto"]) is None
