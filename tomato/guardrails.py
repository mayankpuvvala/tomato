"""PII redaction, blocked topics, JSON-schema validation."""
import json
import re
import unicodedata

import jsonschema
import referencing

# Invisible but not category Cf: the grapheme joiner and variation selectors.
_INVISIBLE = re.compile("[\u034f\u180b-\u180d\ufe00-\ufe0f\U000e0100-\U000e01ef]")


def normalise(text):
    """What a reader sees: compatibility forms folded (full-width "@"), digits of any script made ASCII and
    invisible characters dropped. Returns (normalised, index) where index[i] is the source position."""
    if text.isascii():
        return text, None
    out, index = [], []
    for position, char in enumerate(text):
        if unicodedata.category(char) == "Cf" or _INVISIBLE.match(char):  # zero-width space, joiners, variation marks
            continue
        digit = unicodedata.decimal(char, None)
        folded = str(digit) if digit is not None else unicodedata.normalize("NFKC", char)
        out.append(folded)
        index.extend([position] * len(folded))
    return "".join(out), index
# Bounded and anchored at the start of the local part, so long inputs cannot cause quadratic matching.
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,254}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}")
# Order matters: e-mail first, then Aadhaar (12 digits) before phone (10 digits).
_PATTERNS = [
    ("EMAIL", _EMAIL),
    ("EMAIL", re.compile(  # "name [at] example [dot] com"
        r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}\s?[\[(]\s?(?i:at)\s?[\])]\s?[A-Za-z0-9-]{1,63}"
        r"(?:\s?(?:[\[(]\s?(?i:dot)\s?[\])]|\.)\s?[A-Za-z]{2,24}){1,4}")),
    ("PAN", re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}[ -]\d{4}[ -]?[A-Z](?![A-Za-z0-9])")),
    ("PAN", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![A-Za-z0-9])")),
    ("AADHAAR", re.compile(r"(?<![\d+])[2-9]\d{3}[\s./_-]{0,2}\d{4}[\s./_-]{0,2}\d{4}(?!\d)")),
    # Any grouped 4-4-4 number: real Aadhaar never starts 0 or 1, but people test with "1234 5678 9012".
    ("AADHAAR", re.compile(r"(?<![\d+])(?<!\d[ -])\d{4}[ -]\d{4}[ -]\d{4}(?![ -]?\d)")),
    ("PHONE", re.compile(
        # Indian mobile: ten digits starting 6-9, separated any way people type them
        r"(?<!\d)(?<!\d\.)(?:(?:\+|00)91[\s./_-]{0,2}|0)?\(?[6-9](?:\)?[\s./_-]{0,2}\d){9}(?!\d)"
        r"|(?<!\w)\+\d{1,3}[\s.-]?\(?\d{2,4}\)?[\s.-]?\d{3,4}[\s.-]?\d{3,4}(?!\d)"   # international
        r"|(?<!\w)\(\d{3}\)\s?\d{3}[\s.-]\d{4}(?!\d)")),
]
# Hindi: a run of 10 or more spoken digits ("नौ आठ सात ...") is treated as a phone number.
_HI_WORD = "(?:शून्य|एक|दो|तीन|चार|पांच|पाँच|छह|छः|सात|आठ|नौ)"
_HI_SPOKEN = re.compile(rf"(?:{_HI_WORD}[\s,-]*){{10,}}")


_EN_WORD = "(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_EN_SPOKEN = re.compile(rf"(?<![A-Za-z])(?i:(?:{_EN_WORD}(?![A-Za-z])[\s,-]*){{10,}})")


def redact(text: str):
    """Returns (clean_text, number_of_replacements)."""
    if not text:
        return text, 0
    normalised, index = normalise(text)
    spans = []
    taken = bytearray(len(normalised))  # positions already claimed; keeps the whole pass linear
    for label, pattern in _PATTERNS:
        for match in pattern.finditer(normalised):
            start, end = match.span()
            if not any(taken[start:end]):
                taken[start:end] = b"\x01" * (end - start)
                spans.append((start, end, label))
    for match in [*_HI_SPOKEN.finditer(normalised), *_EN_SPOKEN.finditer(normalised)]:
        spans.append((match.start(), match.start() + len(match.group().rstrip(" ,-")), "PHONE"))
    if not spans:
        return text, 0
    if index is not None:  # map back onto the original text
        spans = [(index[start], index[end - 1] + 1, label) for start, end, label in spans]
    out, last = [], 0
    for start, end, label in sorted(spans):
        if start >= last:
            out.append(text[last:start])
            out.append(f"[{label}_REDACTED]")
            last = end
    out.append(text[last:])
    return "".join(out), len(spans)


_UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")


def safe_id(value):
    """For correlation ids and route names: redact PII but leave UUIDs searchable."""
    value = (value or "")[:100]
    generated = re.fullmatch(r"[a-z]{2,16}-(?=[0-9]*[a-f])[0-9a-f]{16}", value)  # e.g. agent-1a2b3c4d5e6f7a8b
    return value if generated or _UUID.search(value) else redact(value)[0]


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
            out[key], n = _redact_arguments(item) if key == "arguments" else redact_value(item)
            total += n
        return out, total
    return value, 0


def _redact_arguments(text):
    """Tool arguments are JSON in a string: redact the parsed values so the result stays valid JSON."""
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return redact_value(text)

    def walk(value):
        if isinstance(value, dict):
            return {walk(k): walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
            clean, n = redact(str(value))
            if n:
                found.append(n)
                return clean
        return value

    found = []
    clean = walk(parsed)
    return (json.dumps(clean), sum(found)) if found else (text, 0)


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


_LEET = {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"}


def blocked_topic(messages, topics):
    """First blocked topic found in any user message, else None. Keyword based (see README limits)."""
    if not topics:
        return None
    text = " ".join(text_of(m.get("content")) for m in messages if m.get("role") == "user")
    text = " ".join(normalise(text)[0].lower().split())
    # "g a m b l i n g" reads as one word
    text += " " + " ".join(m.replace(" ", "") for m in re.findall(r"(?<!\w)(?:\w ){3,}\w(?!\w)", text))
    # Spellings that dodge a plain match: stock-tips, c.r.i.c.k.e.t, cr1cket
    text = " ".join([text, re.sub(r"[-_]+", " ", text), re.sub(r"(?<=\b\w)[.*_-](?=\w\b)", "", text),
                     re.sub(r"(?<=[a-z])[013457@$](?=[a-z])", lambda m: _LEET[m.group()], text)])
    for topic in topics:
        name = " ".join(normalise(topic)[0].lower().split())
        for term in [name, *_TOPIC_TERMS.get(name, [])]:
            if not term:
                continue
            boundary = r"(?<!\w)" + re.escape(term) + r"(?:s|es|ing|ed)?(?!\w)"
            if re.search(boundary, text):
                return topic
    return None


def _uses_regex(node):
    """True if any object in the schema could act as a regex keyword. Every branch is walked, because a $ref can
    point anywhere (into "default", "const" or a "properties" map). A property named "pattern" has an object, not a
    string, and a "patternProperties" key made only of letters is a harmless literal."""
    if isinstance(node, list):
        return any(_uses_regex(item) for item in node)
    if not isinstance(node, dict):
        return False
    if isinstance(node.get("pattern"), str):
        return True
    regexes = node.get("patternProperties")
    if isinstance(regexes, dict) and not all(re.fullmatch(r"\$?[A-Za-z_]+", str(key)) for key in regexes):
        return True
    return any(_uses_regex(value) for value in node.values())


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
        # The schema comes from the caller: a regex can stall the event loop, and a remote $ref would be fetched
        # (internal URLs, local files) unless the registry is empty.
        if _uses_regex(schema):
            return None, "invalid schema: pattern and patternProperties are not supported"
        try:
            validator = jsonschema.validators.validator_for(schema)
            validator.check_schema(schema)
            validator(schema, registry=referencing.Registry()).validate(value)
        except jsonschema.ValidationError as exc:
            return None, f"{'/'.join(map(str, exc.absolute_path)) or '<root>'}: {exc.message}"[:300]
        except jsonschema.SchemaError as exc:
            return None, f"invalid schema: {exc.message}"[:300]
        except Exception:  # unresolvable or endlessly recursive $ref
            return None, "invalid schema: unresolvable $ref (only references inside the schema are supported)"
    elif not isinstance(value, dict):
        return None, "expected a JSON object"
    return body, None
