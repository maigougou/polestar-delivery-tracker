"""Latest authenticated business responses for the private management view only."""
import re
from datetime import timedelta

from .diff import SECRET_KEY
from .storage import from_stamp, read, save, stamp

SOURCES = (
    ("order", "Order details", "GetOrderModel"),
    ("finance", "Finance and handover", "financeinformation"),
    ("delivery", "Delivery window", "delivery-date"),
)
SENSITIVE = re.compile(
    r"cookie|(?:api|private|secret)[_-]?key|client[_-]?secret|(?:^|[_-])secret$|"
    r"authorization|signature|(?:^|[a-z])token$|(?:^|[_-])session[_-]?id$|code[_-]?verifier", re.I)
SIGNED = re.compile(
    r"[?&](?:x-(?:amz|goog)-[^=&#]+|sig(?:n(?:ature)?)?|[^=&#]*token|key-pair-id|"
    r"api[_-]?key|authorization|code|password|secret|policy|credential)=", re.I)
HIDDEN = "[redacted]"


def redact(value):
    """Retain business fields, including false, null, empty strings and containers."""
    if isinstance(value, dict):
        return {key: HIDDEN if (SECRET_KEY.search(key) or SENSITIVE.search(key)) and v is not None
                else redact(v) for key, v in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        if re.search(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9_./+~-]{8,}", value, re.I):
            return HIDDEN
        if SIGNED.search(value):
            value = re.split(r"[?#]", value, maxsplit=1)[0] + HIDDEN
        value = re.sub(r"(?i)(https?://)[^/?#\s]*@", r"\1", value)
    return value


def _cached(store, state, now):
    saved = read(store.responses, {})
    if not state.get("owner") or saved.get("owner") != state["owner"]:
        return {}
    cutoff = stamp(now - timedelta(days=90))
    saved["sources"] = {key: row for key, row in saved.get("sources", {}).items()
                        if row.get("stamp", "") >= cutoff}
    return saved


def save_responses(store, state, now, payloads, errors, *, backfill=False):
    if not state.get("web_account", {}).get("connected"):
        return
    entries = _cached(store, state, now).get("sources", {})
    for key, _, _ in SOURCES:
        if key in payloads:
            when = state["latest"] if backfill and key == "order" else stamp(now)
            entries[key] = {"stamp": when, "data": redact(payloads[key])}
    save(store.responses, {"owner": state["owner"], "snapshot": state["latest"],
                           "sources": entries, "errors": errors})


def response_data(store, state, now):
    """The handler checks the account, order owner, transport and Web password."""
    cached = _cached(store, state, now)
    entries = cached.get("sources", {})
    errors = cached.get("errors", {})
    result = []
    for key, name, operation in SOURCES:
        entry = entries.get(key)
        error = errors.get(key)
        if state.get("blocked") or set(state.get("problems", {})) - {"fallback", "handover"}:
            error = error or "The latest order check did not finish."
        if not entry:
            error = error or "No response yet. Select Check now under Account."
        elif cached["snapshot"] != state.get("latest"):
            error = "Could not save the latest response. Showing the last successful result."
        result.append(dict(key=key, name=name, operation=operation, error=error,
                           time=from_stamp(entry["stamp"]).astimezone(now.tzinfo).isoformat() if entry else None,
                           data=entry["data"] if entry else None))
    return {"sources": result}
