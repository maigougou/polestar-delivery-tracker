"""Compare two successful data.order snapshots without modifying either one."""

import re
from urllib.parse import parse_qsl, urlsplit

DEFAULT_IGNORE = ("version", "pricesAreUpdating", "@temporary_urls")
_TEMPORARY_KEYS = {
    "signature", "sig", "sign", "token", "access_token", "timestamp", "ts",
    "expires", "expiry", "exp", "x-amz-signature", "x-amz-expires",
    "x-goog-signature", "x-goog-expires",
}
SECRET_KEY = re.compile(
    r"password|(?:access|refresh|id|bearer|bot)[_-]?token|^token$|^authorization$", re.I
)
_PRIVATE = re.compile(
    r"ssn|accountNumber|iban|bankSortCode|personalNumber|identifier|driversLicense|"
    r"birthDate|dateOfBirth|address|email|phoneNumber|insurancePolicyHolder|"
    r"additionalInformation(?:\[\d+\])?\.value|(?:consumer|driver|salesContractSigners|registeredOwners|"
    r"possessors|paymentInformation)(?:\[\d+\])?\.\w*name$", re.I,
)
_MISSING = object()


def _stable_url(value: str) -> str:
    """Keep a newly posted document or a change to the document's path visible."""
    if not value.lower().startswith(("https://", "http://", "/")):
        return value
    try:
        url = urlsplit(value)
    except ValueError:
        return value
    for key, _ in parse_qsl(url.query, keep_blank_values=True):
        if key.lower() in _TEMPORARY_KEYS:
            return url._replace(query="", fragment="").geturl()
    return value


def flatten(order: dict, ignore: tuple[str, ...] = DEFAULT_IGNORE) -> dict:
    """Use dotted field paths and numeric [indices]. Only * and ? are wildcards."""
    rules = [
        re.compile(re.escape(pattern).replace(r"\*", ".*").replace(r"\?", "."))
        for pattern in ignore if pattern and pattern != "@temporary_urls"
    ]
    result = {}

    def visit(path, name, value):
        if SECRET_KEY.search(name) or any(r.fullmatch(path) or r.fullmatch(name) for r in rules):
            return
        if isinstance(value, dict) and value:
            for key, item in value.items():
                visit(f"{path}.{key}" if path else key, key, item)
        elif isinstance(value, list) and value:
            for index, item in enumerate(value):
                visit(f"{path}[{index}]", f"[{index}]", item)
        elif path:
            if isinstance(value, str) and "@temporary_urls" in ignore:
                value = _stable_url(value)
            result[path] = value

    visit("", "", order)
    return result


def _important(path: str, before, after) -> bool:
    lower = path.lower()
    key = lower.split(".")[-1]
    if lower.startswith("state.") and (type(before) is bool or type(after) is bool):
        return True
    if key in ("vin", "vinnumber", "vehicleidentificationnumber"):
        return not before and bool(after)
    if "suggestedhandovertimes" in lower:
        return bool(after)
    if "financingstatus" in lower or ("finance" in lower and "status" in key):
        return True
    if "invoice" in lower and after:
        return True
    if "delivery" in lower or "handover" in lower:
        return ("date" in key or "time" in key or key in {
            "start", "end", "acceptedhandover", "estimateddelivery", "eta",
            "vehicledepartedtofinaldeliverypoint", "handovercompletedat", "handoversuggestedat",
        })
    return False


def compare(previous: dict | None, current: dict,
            ignore: tuple[str, ...] = DEFAULT_IGNORE) -> list[dict]:
    """Return JSON-safe changes. A missing field and a JSON null are distinct."""
    if previous is None:
        return []
    old = flatten(previous, ignore)
    new = flatten(current, ignore)
    changes = []
    paths = old.keys() | new.keys()
    # Expanding salesInvoice: null to an object adds its children. Reporting
    # "salesInvoice deleted" alongside the newly issued document is misleading.
    parents = {p[:m.start()] for p in paths for m in re.finditer(r"\.|\[", p)}
    for path in sorted(paths - parents):
        before = old.get(path, _MISSING)
        after = new.get(path, _MISSING)
        # Python considers True == 1. A boolean changing type is significant.
        if before == after and type(before) is type(after):
            continue
        if before is _MISSING:
            kind, before = "added", None
        elif after is _MISSING:
            kind, after = "removed", None
        else:
            kind = "changed"
        important = _important(path, before, after)
        if _PRIVATE.search(path):
            before = None if before is None else "[redacted]"
            after = None if after is None else "[redacted]"
        changes.append({
            "path": path, "kind": kind, "before": before, "after": after,
            "important": important,
        })
    return changes
