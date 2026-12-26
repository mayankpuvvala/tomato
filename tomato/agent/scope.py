"""Off-topic guard for the refund agent. It runs before any model call, so chit-chat costs no tokens.

Keyword based: it errs towards letting a message through, and the system prompt covers what slips past."""
import re

from . import orders

REFUSAL = "I can only help with Tomato orders and refunds. Please tell me your order number and what went wrong."

_TOPIC = re.compile(
    r"\d{4,}"  # an order number
    r"|\b(orders?|ordered|refunds?|refunded|money|amount|pay|paid|payment|charged?|price|cancel\w*|return\w*|replace\w*"
    r"|deliver\w*|arriv\w*|receiv\w*|late|delay\w*|missing|wrong|damaged?|broken|spoil\w*|spilt|spilled|stale|cold"
    r"|food|meal|box|item|parcel|package|basket|grocer\w*|biryani|paneer|eligible|complain\w*|issue|problem|support"
    r"|wapas|paise|paisa|khana|kharab)\b"
    r"|ऑर्डर|रिफंड|पैसे|पैसा|वापस|वापिस|खाना|डिलीवरी", re.I)
# Short replies that only mean something after an on-topic message.
_FOLLOW_UP = re.compile(r"^\W*(yes|yeah|yep|no|nope|ok|okay|sure|why|when|how (much|long)|what about|and|thanks?|thank you"
                        r"|please|go ahead|proceed|confirm\w*|don'?t|do not|that|this|it|the (first|second|other)|haan|nahi"
                        r"|हाँ|हां|नहीं|जी)(?!\w)", re.I)


def in_scope(message, started):
    """started: the conversation already has an on-topic message."""
    if _TOPIC.search(message):
        return True
    return started and len(message.split()) <= 12 and (orders.confirms(message) or bool(_FOLLOW_UP.search(message)))
