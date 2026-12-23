"""Semantic cache. A hit needs: same scope (exact), cosine >= team threshold, AND the same content words.
Similarity alone is not trusted: "gold members" and "silver members" embed almost identically."""
import hashlib
import json
import re

from . import guardrails

_PERSONAL = re.compile(
    r"\d"
    r"|\b(?:my|our)\s+(?:\w+\s+)?(?:order|account|refund|payment|balance|bill|delivery|subscription|wallet|address|booking|ticket|card|name)s?\b"
    r"|\bi\s+(?:ordered|paid|received|bought|was charged)\b"
    r"|\b(?:order|account)\s*(?:id|number|#)"
    r"|\b(?:today|now|yesterday|tomorrow|tonight|latest|current|currently)\b"
    r"|_REDACTED\]", re.I)
_FILLER = set("""a an the is are was were be been do does did can could would will should may might what how why when
where which who whom whose please kindly tell me you your we us our i my it its this that these those of on in at to
for from about with by and or as if there here explain describe give work works working hi hello hey thanks detail
details information info some any more know want need like get got so just""".split())
_NEGATIONS = {"not", "no", "never", "without", "except", "cannot", "cant", "dont", "isnt", "arent", "wont"}


def content_words(text):
    words = re.findall(r"\w+", text.lower().replace("’", "'").replace("'s", "").replace("n't", "nt"), re.UNICODE)
    out = set()
    for word in words:
        if word in _FILLER:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.add(word)
    return out


def same_question(a, b):
    wa, wb = content_words(a), content_words(b)
    return wa == wb and bool(wa & _NEGATIONS) == bool(wb & _NEGATIONS)


def eligible(body, messages, redactions):
    """Returns the query text to cache on, or None (bypass)."""
    if body.get("tools") or body.get("functions") or body.get("response_format") or redactions:
        return None
    if (body.get("temperature") or 0) > 0.3 or (body.get("n") or 1) > 1:
        return None
    users = [m for m in messages if m.get("role") == "user"]
    if len(users) != 1 or any(m.get("role") not in ("system", "developer", "user") for m in messages):
        return None
    if not isinstance(users[0].get("content"), str):
        return None
    query = users[0]["content"].strip()
    return None if not query or len(query) > 2000 or _PERSONAL.search(query) else query


def scope(team_id, prompt_ref, policy, route, body, messages):
    parts = [team_id, prompt_ref, policy, route, body.get("model"),
             [guardrails.text_of(m.get("content")) for m in messages if m.get("role") != "user"],
             [body.get(k) for k in ("temperature", "top_p", "max_tokens", "max_completion_tokens", "stop", "seed")]]
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


def _vector(values):
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"


async def lookup(pool, team_id, scope_key, query, embedding, threshold):
    rows = await pool.fetch(
        "SELECT query, response, 1 - (embedding <=> $3::vector) AS similarity FROM semantic_cache "
        "WHERE team_id=$1 AND scope=$2 AND expires_at > now() ORDER BY embedding <=> $3::vector LIMIT 5",
        team_id, scope_key, _vector(embedding))
    for row in rows:
        if row["similarity"] >= threshold - 1e-6 and same_question(query, row["query"]):
            return row["response"]
    return None


async def store(pool, team_id, scope_key, query, embedding, response, ttl_s):
    await pool.execute(
        "INSERT INTO semantic_cache (team_id, scope, query, embedding, response, expires_at) "
        "VALUES ($1,$2,$3,$4::vector,$5, now() + make_interval(secs => $6))",
        team_id, scope_key, query, _vector(embedding), response, float(ttl_s))
