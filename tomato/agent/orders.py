"""Mock orders database (SQLite) and the four agent tools. Policy and confirmation are enforced here in code,
not left to the model."""
import json
import os
import re
import sqlite3
from datetime import date, timedelta

REFUND_WINDOW_DAYS = 7
_STRONG = {"yes", "yeah", "yep", "sure", "ok", "okay", "proceed", "confirm", "confirmed", "go", "haan", "हाँ", "हां"}
_SOFT = {"please", "ahead", "do", "it", "create", "the", "refund", "request", "with", "that", "now", "thank", "you", "ji",
         "i", "want", "and", "process", "for", "order", "like", "would", "id", "i'd", "जी"}


def confirms(message, order_id=None):
    """Only a short, unambiguous yes. Every token must be expected: other words, other scripts, numbers and
    questions all mean "not yet"."""
    words = [w.strip(".,!;:'\"()-।#") for w in (message or "").lower().split()]
    words = [w for w in words if w and w != order_id]  # naming the order on offer is fine; any other number is not
    return ("?" not in (message or "") and 0 < len(words) <= 8
            and bool(_STRONG & set(words)) and set(words) <= _STRONG | _SOFT)


def connect(path=None):
    db = sqlite3.connect(path or os.environ.get("AGENT_DB", ":memory:"), check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS orders (order_id TEXT PRIMARY KEY, customer TEXT, phone TEXT, item TEXT,
      amount_inr REAL, delivery_fee_inr REAL, status TEXT, delivered_on TEXT);
    CREATE TABLE IF NOT EXISTS refunds (refund_id TEXT PRIMARY KEY, order_id TEXT UNIQUE, amount_inr REAL);
    """)
    today = date.today()
    for row in [("12345", "Asha", "9876543210", "Paneer meal box", 499, 0, "delivered", 3),
                ("67890", "Ravi", "9123456780", "Biryani family pack", 899, 40, "delivered", 40),
                ("24680", "Meena", "9988776655", "Grocery basket", 1250, 50, "out_for_delivery", None)]:
        delivered = None if row[7] is None else (today - timedelta(days=row[7])).isoformat()
        db.execute("INSERT OR REPLACE INTO orders VALUES (?,?,?,?,?,?,?,?)", (*row[:7], delivered))
    db.commit()
    return db


def get_order(db, order_id, **_):
    row = db.execute("SELECT * FROM orders WHERE order_id=?", (str(order_id),)).fetchone()
    if not row:
        return {"error": "order_not_found", "order_id": str(order_id)}
    return {**dict(row), "phone": "******" + row["phone"][-4:]}  # the model never needs the full number


def check_refund_eligibility(db, order_id, **_):
    order = get_order(db, order_id)
    if "error" in order:
        return order
    if order["status"] != "delivered":
        return {"eligible": False, "reason": "order has not been delivered yet"}
    days = (date.today() - date.fromisoformat(order["delivered_on"])).days
    if days > REFUND_WINDOW_DAYS:
        return {"eligible": False, "reason": f"delivered {days} days ago; refunds close after {REFUND_WINDOW_DAYS} days"}
    return {"eligible": True, "reason": f"delivered {days} days ago"}


def calculate_refund_amount(db, order_id, **_):
    verdict = check_refund_eligibility(db, order_id)
    if not verdict.get("eligible"):
        return verdict
    order = get_order(db, order_id)
    return {"eligible": True, "order_id": str(order_id), "refund_amount_inr": order["amount_inr"] - order["delivery_fee_inr"],
            "note": "Ask the customer to confirm before creating the request."}


def create_refund_request(db, order_id, session, **_):
    order_id = str(order_id)
    existing = db.execute("SELECT * FROM refunds WHERE order_id=?", (order_id,)).fetchone()
    if existing:
        return {**dict(existing), "status": "already_created"}
    offer = session.get("pending")
    if (not offer or offer["order_id"] != order_id or offer["turn"] != session["turn"] - 1
            or not confirms(session["last_user"], order_id)):
        return {"error": "confirmation_required",
                "message": "State the refund amount in digits and wait for the customer to reply yes before creating the request."}
    amount = calculate_refund_amount(db, order_id)
    if not amount.get("eligible"):
        return amount
    refund_id = f"RF-{order_id}"
    db.execute("INSERT OR IGNORE INTO refunds VALUES (?,?,?)", (refund_id, order_id, amount["refund_amount_inr"]))
    db.commit()
    return {"refund_id": refund_id, "order_id": order_id, "amount_inr": amount["refund_amount_inr"], "status": "created"}


TOOLS = {f.__name__: f for f in (get_order, check_refund_eligibility, calculate_refund_amount, create_refund_request)}


def call(db, session, name, arguments):
    try:
        args = json.loads(arguments or "{}")
        result = TOOLS[name](db, session=session, order_id=args["order_id"])
    except (KeyError, ValueError, TypeError):
        return {}, {"error": "bad_tool_call", "message": f"{name} needs an order_id"}
    return args, result


SCHEMAS = [{"type": "function", "function": {"name": name, "description": description, "parameters": {
    "type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}}}
    for name, description in [
        ("get_order", "Look up an order."),
        ("check_refund_eligibility", "Check whether an order can be refunded."),
        ("calculate_refund_amount", "Calculate the refund amount. Always call this before offering a refund."),
        ("create_refund_request", "Create the refund. Only after the customer has confirmed with yes.")]]


def pending_offer(session, calls, reply):
    """Which refund may a "yes" in the NEXT message create? Exactly one order, whose amount the customer was
    just told: freshly quoted, refused for lack of consent, or still on offer from the previous turn."""
    quotes = session.setdefault("quotes", {})
    touched = set()
    for c in calls:
        result, order_id = c["result"], str(c["arguments"].get("order_id", ""))
        if c["name"] == "calculate_refund_amount" and result.get("eligible"):
            quotes[order_id] = result["refund_amount_inr"]
            touched.add(order_id)
        elif result.get("error") == "confirmation_required":
            touched.add(order_id)
        elif c["name"] == "create_refund_request" and result.get("refund_id"):
            quotes.pop(order_id, None)
    previous = session.get("pending")
    if not touched and previous and previous["turn"] == session["turn"] - 1:
        touched.add(previous["order_id"])
    stated = [o for o in touched if o in quotes and str(int(quotes[o])) in reply.replace(",", "")]
    return {"order_id": stated[0], "turn": session["turn"]} if len(stated) == 1 else None
