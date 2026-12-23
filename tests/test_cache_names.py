from tomato import cache, guardrails


def _query(text):
    return cache.eligible({}, [{"role": "user", "content": text}], 0)


def test_sentence_opener_before_company_is_not_a_person():
    for text in ("Explain Tomato's refund policy", "Describe Tomato's delivery booking rules",
                 "Summarise Tomato's refund rules"):
        assert _query(text) == text, text


def test_named_people_still_bypass():
    for text in ("Ravi Kumar's order status", "Tell me Ravi Kumar's refund", "Explain Priya Sharma's account"):
        assert _query(text) is None, text


def test_only_shared_mailboxes_are_ignored_when_deciding_to_store():
    assert guardrails.redact(cache.without_role_addresses("Write to support@tomato.com or Help@tomato.co.in."))[1] == 0
    for text in ("Write to ravi.kumar@gmail.com", "ravi.support@gmail.com", "support@tomato.com, phone 9876543210"):
        assert guardrails.redact(cache.without_role_addresses(text))[1] == 1, text
