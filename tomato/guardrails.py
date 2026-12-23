"""PII redaction, blocked topics, JSON-schema validation."""
import json
import re

import jsonschema

_DEVANAGARI = str.maketrans("०१२३४५६७८९", "0123456789")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Order matters: e-mail first, then Aadhaar (12 digits) before phone (10 digits).
_PATTERNS = [
    ("EMAIL", _EMAIL),
    ("PAN", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![A-Za-z0-9])")),
    ("AADHAAR", re.compile(r"(?<![\d+])[2-9]\d{3}([ -]?)\d{4}\1\d{4}(?!\d)")),
    ("PHONE", re.compile(
        r"(?<![\w])(?:(?:\+|00)91[\s.-]?|0)?\(?[6-9]\d{4}\)?[\s.-]?\d{5}(?!\d)"          # Indian mobile
        r"|(?<![\w])(?:(?:\+|00)91[\s.-]?|0)?[6-9]\d{2}[\s.-]\d{3}[\s.-]\d{4}(?!\d)"     # 3-3-4 grouping
        r"|(?<![\w])\+\d{1,3}[\s.-]?\(?\d{2,4}\)?[\s.-]?\d{3,4}[\s.-]?\d{3,4}(?!\d)"    # international
        r"|(?<![\w])\(\d{3}\)\s?\d{3}[\s.-]\d{4}(?!\d)")),
]
# Hindi: a run of 10 or more spoken digits ("नौ आठ सात ...") is treated as a phone number.
_HI_WORD = "(?:शून्य|एक|दो|तीन|चार|पांच|पाँच|छह|छः|सात|आठ|नौ)"
_HI_SPOKEN = re.compile(rf"(?:{_HI_WORD}[\s,-]*){{10,}}")


def redact(text: str):
    """Returns (clean_text, number_of_replacements)."""
    if not text:
        return text, 0
    normalised = text.translate(_DEVANAGARI)  # same length, so spans map onto the original
    spans = []
    for label, pattern in _PATTERNS:
        for match in pattern.finditer(normalised):
            if not any(match.start() < end and start < match.end() for start, end, _ in spans):
                spans.append((match.start(), match.end(), label))
    for match in _HI_SPOKEN.finditer(normalised):
        spans.append((match.start(), match.start() + len(match.group().rstrip(" ,-")), "PHONE"))
    if not spans:
        return text, 0
    out, last = [], 0
    for start, end, label in sorted(spans):
        if start >= last:
            out.append(text[last:start])
            out.append(f"[{label}_REDACTED]")
            last = end
    out.append(text[last:])
    return "".join(out), len(spans)


def redact_value(value):
    """Redact every string inside a JSON-like value."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        items = [redact_value(v) for v in value]
        return [i[0] for i in items], sum(i[1] for i in items)
    if isinstance(value, dict):
        out, total = {}, 0
        for key, item in value.items():
            if key == "extra_content":  # opaque provider signature; rewriting it breaks the tool round trip
                out[key] = item
                continue
            out[key], n = redact_value(item)
            total += n
        return out, total
    return value, 0


def redact_messages(messages):
    total, out = 0, []
    for message in messages:
        clean = dict(message)
        for field in ("content", "tool_calls", "function_call", "name"):
            if clean.get(field) is not None:
                clean[field], n = redact_value(clean[field])
                total += n
        out.append(clean)
    return out, total


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


_TOPIC_TERMS = {
    "gambling": ["gamble", "gambling", "casino", "betting", "place a bet", "poker", "roulette", "blackjack",
                 "slot machine", "lottery", "jackpot", "sportsbook", "satta", "जुआ", "सट्टा"],
    "politics": ["politics", "political", "election", "vote for", "political party", "prime minister", "parliament"],
    "violence": ["violence", "kill", "murder", "assault", "attack someone", "hurt someone"],
    "weapons": ["weapon", "firearm", "gun", "rifle", "pistol", "ammunition", "explosive", "bomb"],
    "drugs": ["drugs", "cocaine", "heroin", "marijuana", "cannabis", "narcotic", "methamphetamine"],
    "adult": ["porn", "pornography", "sexually explicit", "nsfw", "erotic"],
    "medical": ["diagnosis", "diagnose", "prescription", "dosage", "medical advice"],
    "crypto": ["crypto", "cryptocurrency", "bitcoin", "ethereum", "altcoin", "nft"],
    "religion": ["religion", "religious"],
}


def blocked_topic(messages, topics):
    """First blocked topic found in any user message, else None. Keyword based (see README limits)."""
    if not topics:
        return None
    text = " ".join(text_of(m.get("content")) for m in messages if m.get("role") == "user").lower()
    for topic in topics:
        for term in [topic.lower(), *_TOPIC_TERMS.get(topic.lower(), [])]:
            if not term:
                continue
            boundary = r"(?<!\w)" + re.escape(term) + r"(?:s|es|ing|ed)?(?!\w)"
            if re.search(boundary, text):
                return topic
    return None


def validate_json(text, schema):
    """Returns (cleaned_json_text, None) or (None, reason)."""
    body = (text or "").strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", body, re.S)
    if fenced:
        body = fenced.group(1)
    try:
        value = json.loads(body)
    except ValueError as exc:
        return None, f"not valid JSON: {exc}"
    if schema:
        try:
            jsonschema.validate(value, schema)
        except jsonschema.ValidationError as exc:
            return None, f"{'/'.join(map(str, exc.absolute_path)) or '<root>'}: {exc.message}"[:300]
        except jsonschema.SchemaError as exc:
            return None, f"invalid schema: {exc.message}"[:300]
    elif not isinstance(value, dict):
        return None, "expected a JSON object"
    return body, None
