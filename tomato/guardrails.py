"""PII redaction, blocked topics, JSON-schema validation."""
import json
import re
import time
import unicodedata

import jsonschema
import referencing
import regex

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
    ("PHONE", re.compile(
        # Indian mobile: ten digits starting 6-9, separated any way people type them
        r"(?<!\d)(?<!\d\.)(?:(?:\+|00)91[\s./_-]{0,2}|0)?\(?[6-9](?:\)?[\s./_-]{0,2}\d){9}(?!\d)"
        r"|(?<!\w)\+\d{1,3}[\s.-]?\(?\d{2,4}\)?[\s.-]?\d{3,4}[\s.-]?\d{3,4}(?!\d)"   # international
        r"|(?<!\w)\(\d{3}\)\s?\d{3}[\s.-]\d{4}(?!\d)")),
]
# Hindi: a run of 10 or more spoken digits ("नौ आठ सात ...") is treated as a phone number.
_HI_WORD = "(?:शून्य|ज़ीरो|जीरो|सिफ़र|सिफर|एक|दो|तीन|चार|पांच|पाँच|छह|छः|छे|सात|आठ|नौ)"
_HI_SPOKEN = re.compile(rf"(?:(?:(?:डबल|ट्रिपल)\s*)?{_HI_WORD}[\s,-]*){{4,}}")
_REPEAT = {"double": 2, "triple": 3, "डबल": 2, "ट्रिपल": 3}


# Any 4-4-4 number. Real Aadhaar never starts 0 or 1, but people test with "1234 5678 9012"; without the
# word nearby such a number (and a list of years) is left alone.
_AADHAAR_ANY = re.compile(r"(?<![\d+])(?<!\d[ -])\d{4}[ -]?\d{4}[ -]?\d{4}(?![ -]?\d)")
_AADHAAR_WORD = re.compile(r"aadhaa?r|(?<![a-z])(?:adhaa?r|uid(?:ai)?(?![a-z]))|\u0906\u0927\u093e\u0930", re.I)


def _near_aadhaar(text, start, end, hint):
    return hint or _AADHAAR_WORD.search(text, max(0, start - 60), end + 40) is not None


def _years_or_range(value):
    """"2019 2020 2021" and "2000-3000-4000" are not identity numbers."""
    groups = re.findall(r"\d{4}", value)
    return (len(groups) == 3 and (all(g[:2] in ("19", "20") for g in groups) or all(g.endswith("00") for g in groups)))


# English number words, and Hindi ones written in English letters. "do" and "sat" are English words too, but only
# a run that stands for 10 or more digits counts.
_EN_WORD = ("(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|shunya|shoonya|sifar|ek|do|teen|tin|"
            "chaar|char|paanch|panch|chhah|chhe|che|chah|saat|sat|aath|ath|nau)")
_EN_SPOKEN = re.compile(rf"(?<![A-Za-z])(?i:(?:(?:(?:double|triple)[\s-]*)?{_EN_WORD}(?![A-Za-z])[\s,-]*){{4,}})")


def _spoken_digits(run):
    """How many digits a run of number words stands for ("double nine" is two)."""
    total, times = 0, 1
    for word in re.split(r"[\s,-]+", run.lower().strip(" ,-")):
        repeat = _REPEAT.get(word)
        if repeat:
            times = repeat
        else:
            total, times = total + times, 1
    return total


def redact(text: str, hint=False):
    """Returns (clean_text, number_of_replacements). hint: the surroundings already name Aadhaar."""
    if not text:
        return text, 0
    normalised, index = normalise(text)
    spans = []
    taken = bytearray(len(normalised))  # positions already claimed; keeps the whole pass linear
    def claim(start, end, label):
        if not any(taken[start:end]):
            taken[start:end] = b"\x01" * (end - start)
            spans.append((start, end, label))

    for label, pattern in _PATTERNS:
        if label == "PHONE":  # any 4-4-4 form is claimed before phones can take part of it
            for match in _AADHAAR_ANY.finditer(normalised):
                if _near_aadhaar(normalised, *match.span(), hint):
                    claim(*match.span(), "AADHAAR")
        for match in pattern.finditer(normalised):
            start, end = match.span()
            if label == "AADHAAR" and _years_or_range(match.group()) and not _near_aadhaar(normalised, start, end, hint):
                taken[start:end] = b"\x01" * (end - start)  # nor is it a phone number
                continue
            claim(start, end, label)
    for match in [*_HI_SPOKEN.finditer(normalised), *_EN_SPOKEN.finditer(normalised)]:
        if _spoken_digits(match.group()) < 10:
            continue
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


_AGENT_ID = re.compile(r"agent-[0-9a-f]{16}")


_EXACT_UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")


def safe_id(value, generated_ok=True):
    """For correlation ids and route names: redact PII. Only exact UUIDs and the refund agent's own correlation ids are
    exempt (random hex can look like a phone number); route names never are."""
    value = (value or "")[:100]
    exempt = generated_ok and (_AGENT_ID.fullmatch(value) or _EXACT_UUID.fullmatch(value))
    return value if exempt else redact(value)[0]


def redact_value(value, hint=False):
    """Redact every string inside a JSON-like value."""
    if isinstance(value, str):
        return redact(value, hint)
    if isinstance(value, list):
        items = [redact_value(v, hint) for v in value]
        return [i[0] for i in items], sum(i[1] for i in items)
    if isinstance(value, dict):
        out, total = {}, 0
        for key, item in value.items():
            if key == "extra_content":  # opaque provider signature; rewriting it breaks the tool round trip
                out[key] = item
                continue
            out[key], n = _redact_arguments(item) if key == "arguments" else redact_value(item, hint)
            total += n
        return out, total
    return value, 0


def _redact_arguments(text):
    """Tool arguments are JSON in a string: redact the parsed values so the result stays valid JSON."""
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return redact_value(text)

    def walk(value, hint=False):
        if isinstance(value, dict):
            return {walk(k): walk(v, bool(_AADHAAR_WORD.search(str(k)))) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v, hint) for v in value]
        if isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
            clean, n = redact(str(value), hint)
            if n:
                found.append(n)
                return clean
        return value

    found = []
    clean = walk(parsed)
    return (json.dumps(clean), sum(found)) if found else (text, 0)


def redact_messages(messages):
    total, out, asked = 0, [], False
    for message in messages:
        clean = dict(message)
        # a bare number in reply to "what is your Aadhaar number?" is one
        hint = asked and message.get("role") == "user"
        if message.get("role") == "assistant":
            asked = bool(_AADHAAR_WORD.search(text_of(message.get("content"))))
        for field in ("content", "tool_calls", "function_call", "name"):
            if clean.get(field) is not None:
                clean[field], n = redact_value(clean[field], hint and field == "content")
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
    "gambling": ["gamble", "gambling", "wager", "betting odds", "casino", "betting", "place a bet", "place bets", "bet money", "sports bet", "online bet",
                 "bet on cricket", "bet on ipl", "bet on the match", "bet on matches", "poker", "roulette", "blackjack",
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


# Cyrillic and Greek letters that look like Latin ones. Only applied to words that also hold a Latin letter,
# so real Russian or Greek text is left alone.
_LOOKALIKE = str.maketrans("\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0455\u0456\u0458\u04bb\u0501\u051b\u051d\u03bf\u03b1",
                           "aeopcyxsijhdqwoa")


def _unmix(text):
    return re.sub(r"\w+", lambda m: m.group().translate(_LOOKALIKE) if re.search("[a-z]", m.group()) else m.group(), text)


_LEET = {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"}


def blocked_topic(messages, topics):
    """First blocked topic found in any user message, else None. Keyword based (see README limits)."""
    if not topics:
        return None
    text = " ".join(text_of(m.get("content")) for m in messages if m.get("role") == "user")
    text = _unmix(" ".join(normalise(text)[0].lower().split()))  # "c\u0430sino" with a Cyrillic a
    # "g a m b l i n g" reads as one word
    text += " " + " ".join(m.replace(" ", "") for m in re.findall(r"(?<!\w)(?:\w ){3,}\w(?!\w)", text))
    # Spellings that dodge a plain match: stock-tips, c.r.i.c.k.e.t, cr1cket
    split = re.sub(r"[-_]+", " ", text)
    text = " ".join([text, re.sub(r"(?<=\b\w)[.*_-](?=\w\b)", "", text),
                     re.sub(r"(?<=[a-z])[013457@$](?=[a-z])", lambda m: _LEET[m.group()], text)])
    for topic in topics:
        name = " ".join(normalise(topic)[0].lower().split())
        for term in [name, *_TOPIC_TERMS.get(name, [])]:
            if not term:
                continue
            boundary = r"(?<!\w)" + re.escape(term) + r"(?:s|es|ing|ed)?(?!\w)"
            # hyphens are split only for phrases ("stock-tips"): "kill_switch" is not "kill"
            if re.search(boundary, text) or (" " in term and re.search(boundary, split)):
                return topic
    return None


MAX_PATTERNS, MAX_PATTERN_LENGTH, PATTERN_BUDGET_S = 20, 500, 0.2
# Compiling costs time and memory in proportion to the pattern with its repeats written out: a{100000000} or
# (?:(?:x{50}){50}){50} would stall the gateway, and compile has no timeout. So that size is bounded first.
MAX_PATTERN_EXPANSION = 20_000
_REGEX_TOKEN = re.compile(r"\\[NpPxuU]\{[^}]*\}|\\.|\[\^?\]?(?:\\.|\[:[^\]]*:\]|[^\]\\])*\]|\(\?#[^)]*\)"
                          r"|\{(\d*)(,?)(\d*)\}|.", re.S)
# Verbose mode and version 1 change what braces and brackets mean, which the count below does not follow.
_REGEX_FLAGS = re.compile(r"\(\?[a-zA-Z0-9-]*[xV]")


def expanded_size(pattern):
    """Roughly how many items the pattern holds once {n} repeats are written out; stops at the limit."""
    groups = [[0, 0]]  # per open group: [size of the finished items, size of the last item]
    for match in _REGEX_TOKEN.finditer(pattern):
        token, group = match.group(), groups[-1]
        low, high = match.group(1), match.group(3)
        if low or high:  # {m} {m,} {,n} {m,n} repeats the last item
            group[1] *= max(int(low or 0), int(high or 0), 1)
        elif token == "(":
            groups.append([0, 0])
            continue
        elif token == ")" and len(groups) > 1:
            groups.pop()
            inner, group = group, groups[-1]
            group[0], group[1] = group[0] + group[1], max(sum(inner), 1)
        else:
            group[0], group[1] = group[0] + group[1], 1
        if sum(group) > MAX_PATTERN_EXPANSION:
            return sum(group)
    return sum(map(sum, groups))
_REFS = ("$ref", "$dynamicRef", "$recursiveRef")


def _walk(node):
    """Every dict in the schema, whatever keyword holds it: a $ref can point anywhere."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _patterns(schema):
    found = []
    for node in _walk(schema):
        if isinstance(node.get("pattern"), str):
            found.append(node["pattern"])
        keyed = node.get("patternProperties")
        if isinstance(keyed, dict):
            # a property that is merely named "patternProperties" holds a schema, keyed by schema keywords
            found.extend(str(key) for key in keyed if not re.fullmatch(r"\$?[A-Za-z_]+", str(key)))
    return found


class _SlowPattern(Exception):
    pass


def _regex_validator(base):
    """jsonschema with every caller-supplied regex run by `regex` under one shared time budget, never by `re`."""
    deadline = time.perf_counter() + PATTERN_BUDGET_S

    def search(pattern, text):
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise _SlowPattern
        try:
            return regex.search(pattern, text, timeout=remaining)
        except TimeoutError:
            raise _SlowPattern from None

    def pattern_keyword(validator, pattern, instance, schema):
        if validator.is_type(instance, "string") and isinstance(pattern, str) and not search(pattern, instance):
            yield jsonschema.ValidationError(f"{instance[:80]!r} does not match {pattern[:80]!r}")

    def pattern_properties(validator, patterns, instance, schema):
        if not validator.is_type(instance, "object"):
            return
        for pattern, subschema in patterns.items():
            for name, value in instance.items():
                if search(pattern, name):
                    yield from validator.descend(value, subschema, path=name, schema_path=pattern)

    def additional_properties(validator, allowed, instance, schema):
        if not validator.is_type(instance, "object"):
            return
        known, patterns = schema.get("properties", {}), schema.get("patternProperties", {})
        extras = [n for n in instance if n not in known and not any(search(p, n) for p in patterns)]
        if validator.is_type(allowed, "object"):
            for name in extras:
                yield from validator.descend(instance[name], allowed, path=name)
        elif not allowed and extras:
            yield jsonschema.ValidationError(f"additional properties are not allowed: {', '.join(extras)[:120]}")

    return jsonschema.validators.extend(base, {"pattern": pattern_keyword, "patternProperties": pattern_properties,
                                               "additionalProperties": additional_properties})


def check_schema(schema):
    """Why this schema cannot be enforced, or None. Run before any provider call, so nothing is billed for it."""
    try:
        base = jsonschema.validators.validator_for(schema)
        patterns = _patterns(schema)
        if not patterns:
            base.check_schema(schema)
            return None
        if len(patterns) > MAX_PATTERNS or any(len(p) > MAX_PATTERN_LENGTH for p in patterns):
            return f"not supported: more than {MAX_PATTERNS} patterns or a pattern over {MAX_PATTERN_LENGTH} characters"
        # Anything that could hand a subschema back to the stock validator (and so to `re`) is refused.
        for node in _walk(schema):
            if node is not schema and isinstance(node.get("$schema"), str):
                return "not supported: a nested $schema together with pattern"
            if any(isinstance(node.get(k), str) and not node[k].startswith("#") for k in _REFS):
                return "not supported: a non-local $ref together with pattern"
            if isinstance(node.get("unevaluatedProperties"), (dict, bool)) and any(
                    "patternProperties" in n for n in _walk(schema)):
                return "not supported: unevaluatedProperties together with patternProperties"
        if any(_REGEX_FLAGS.search(p) for p in patterns):
            return "not supported: the x and V regex flags"
        if sum(expanded_size(p) for p in patterns) > MAX_PATTERN_EXPANSION:
            return f"not supported: patterns repeat more than {MAX_PATTERN_EXPANSION} items in total"
        for pattern in patterns:
            regex.compile(pattern)
        base.check_schema(schema, format_checker=None)  # patterns are compiled above, by the engine that runs them
    except jsonschema.SchemaError as exc:
        return exc.message[:200]
    except regex.error as exc:
        return f"bad pattern: {exc}"[:200]
    except Exception:  # e.g. absurdly deep nesting
        return "it could not be processed"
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
        # The schema comes from the caller: a remote $ref would be fetched (internal URLs, local files) unless the
        # registry is empty.
        reason = check_schema(schema)
        if reason:
            return None, f"invalid schema: {reason}"
        try:
            validator = jsonschema.validators.validator_for(schema)
            if _patterns(schema):
                validator = _regex_validator(validator)
                # with "$schema" left in, a "#" $ref would switch back to the stock validator
                schema = {k: v for k, v in schema.items() if k != "$schema"}
            validator(schema, registry=referencing.Registry()).validate(value)
        except jsonschema.ValidationError as exc:
            return None, f"{'/'.join(map(str, exc.absolute_path)) or '<root>'}: {exc.message}"[:300]
        except _SlowPattern:
            return None, "a pattern took too long to evaluate"
        except Exception:  # unresolvable or endlessly recursive $ref
            return None, "invalid schema: unresolvable $ref (only references inside the schema are supported)"
    elif not isinstance(value, dict):
        return None, "expected a JSON object"
    return body, None
