from tomato import cache


def _query(text):
    return cache.eligible({}, [{"role": "user", "content": text}], 0)


def test_sentence_opener_before_company_is_not_a_person():
    for text in ("Explain Tomato's refund policy", "Describe Tomato's delivery booking rules",
                 "Summarise Tomato's refund rules"):
        assert _query(text) == text, text


def test_named_people_still_bypass():
    for text in ("Ravi Kumar's order status", "Tell me Ravi Kumar's refund", "Explain Priya Sharma's account"):
        assert _query(text) is None, text
