"""Tomato refund-resolution agent. It only ever talks to the gateway."""
import hmac
import json
import os
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException
from openai import APIError, AsyncOpenAI
from pydantic import BaseModel, Field

from .. import errors, logs
from ..bodylimit import BodyLimit
from . import orders, scope

SYSTEM = """You are Tomato's refund assistant. Use the tools; never guess order data.
For a refund request: get_order, then check_refund_eligibility, then calculate_refund_amount.
Tell the customer the amount and ask them to confirm. Only after they reply yes, call create_refund_request.
If the order is missing or not eligible, say why, briefly.
Answer only about Tomato orders and refunds. Decline anything else in one sentence."""

app = FastAPI(title="Tomato refund agent", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(BodyLimit, limit=20_000)
logs.setup("refund-agent")
logs.request_logger(app)
errors.install(app)
db = orders.connect()
sessions = {}
MAX_SESSIONS, MAX_TURNS = 1000, 20


def authorised(authorization: str = Header("")):
    """With AGENT_TOKEN set (any public deployment), callers need it: every turn spends the agent team's budget."""
    token = os.environ.get("AGENT_TOKEN", "")
    if token and not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "invalid token")


def client():
    return AsyncOpenAI(base_url=os.environ.get("GATEWAY_URL", "http://localhost:8000") + "/v1",
                       api_key=os.environ["AGENT_API_KEY"], max_retries=2, timeout=60)


class ChatIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)


async def run_turn(session, message, llm):
    session["turn"] += 1
    session["last_user"] = message
    # one id for the whole conversation, so the offer and the refund it led to are found together in the traces
    correlation = session.setdefault("correlation", f"agent-{uuid.uuid4().hex[:16]}")
    history, made = session["history"], []
    history.append({"role": "user", "content": message})
    for _ in range(8):
        response = await llm.chat.completions.create(
            model=os.environ.get("AGENT_MODEL", "auto"), temperature=0,
            messages=[{"role": "system", "content": SYSTEM}, *history], tools=orders.SCHEMAS,
            extra_headers={"X-Correlation-ID": correlation, "X-Tomato-Cache": "off", "X-Tomato-Route": "refund-agent"})
        reply = response.choices[0].message
        if not reply.tool_calls:
            history.append({"role": "assistant", "content": reply.content or ""})
            session["pending"] = orders.pending_offer(session, made, reply.content or "")
            return {"reply": reply.content or "", "tool_calls": made, "correlation_id": correlation}
        history.append({"role": "assistant", "content": reply.content,
                        "tool_calls": [c.model_dump(exclude_none=True) for c in reply.tool_calls]})
        for tool in reply.tool_calls:
            args, result = orders.call(db, session, tool.function.name, tool.function.arguments)
            made.append({"name": tool.function.name, "arguments": args, "result": result})
            history.append({"role": "tool", "tool_call_id": tool.id, "content": json.dumps(result)})
    return {"reply": "I could not finish this request. A support agent will follow up.",
            "tool_calls": made, "correlation_id": correlation}


@app.post("/chat", dependencies=[Depends(authorised)])
async def chat(body: ChatIn):
    session = sessions.setdefault(body.session_id, {"history": [], "pending": None, "turn": 0, "last_user": ""})
    if session["turn"] >= MAX_TURNS:
        raise HTTPException(429, "conversation too long; start a new session")
    while len(sessions) > MAX_SESSIONS:
        sessions.pop(next(iter(sessions)))
    if not scope.in_scope(body.message, bool(session["history"])):
        session["pending"] = None  # a later "yes" no longer answers the offer
        return {"reply": scope.REFUSAL, "tool_calls": [], "correlation_id": session.get("correlation") or "off-topic"}
    checkpoint, before = len(session["history"]), (session["turn"], session["pending"])
    try:
        return await run_turn(session, body.message, client())
    except APIError as exc:
        del session["history"][checkpoint:]
        session["turn"], session["pending"] = before
        raise HTTPException(502, f"gateway error: {getattr(exc, 'status_code', None) or type(exc).__name__}")


@app.get("/orders", dependencies=[Depends(authorised)])
def list_orders():
    return [dict(r) for r in db.execute("SELECT order_id, item, amount_inr, status, delivered_on FROM orders")]


@app.get("/")
def index():
    """For people who open the agent's address in a browser."""
    return {"service": "Tomato refund agent", "status": "running", "api": "POST /chat (needs the agent token)",
            "health": "/healthz", "docs": "https://github.com/mayankpuvvala/tomato"}


@app.get("/healthz")
def healthz():
    return {"ok": True}
