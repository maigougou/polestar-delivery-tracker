"""Extract the current GraphQL query from the Polestar site and validate the full order response."""

import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import quote, urljoin

from .auth import Auth, Endpoints, Session
from .errors import BotError
from .storage import atomic_write


def _valid_query(query: str) -> bool:
    if not re.match(r"query\s+GetOrderModel\b", query) or "${" in query:
        return False
    names = set(re.findall(r"\bfragment\s+(\w+)\s+on\s+", query))
    refs = set(re.findall(r"\.\.\.\s*(\w+)", query)) - {"on"}
    return refs <= names and 0 < query.count("{") == query.count("}")


def build_query(js: str) -> str | None:
    """Collect only named fragments referenced by GetOrderModel, skipping duplicates."""
    query = None
    fragments = {}
    for match in re.finditer(r'`\s*((?:query|fragment)\s+(\w+)\b[^`]*)`', js):
        text = re.sub(r"\$\{[^}]*\}", "", match[1]).strip()
        if text.startswith("fragment"):
            fragments[match[2]] = text
        elif match[2] == "GetOrderModel":
            query = text
    if not query:
        return None
    parts = [query]
    seen = set()
    # Python visits appended fragments too, so this resolves nested dependencies.
    for part in parts:
        for name in re.findall(r"\.\.\.\s*(\w+)", part):
            if name == "on" or name in seen:
                continue
            if name not in fragments:
                return None
            seen.add(name)
            parts.append(fragments[name])
    result = "\n\n".join(parts)
    return result if _valid_query(result) else None


class OrderClient:
    """Pass data_dir=None for a single sign-in with no token or query cache."""

    def __init__(self, email: str, password: str, order_id: str, data_dir: Path | None,
                 *, endpoints: Endpoints = Endpoints(), number: str = ""):
        self.auth = Auth(email, password, data_dir, endpoints)
        self.order_id = order_id
        self.number = number
        self.cache = data_dir / "query.graphql" if data_dir is not None else None
        self.endpoints = endpoints
        self.page = endpoints.site + "/en-ca/order/"
        self.query_fallback = False
        self.handover_error = None
        self.delivery_error = None
        self.sources = {}

    def _check_identity(self, record):
        if record.get("id") and str(record["id"]).lower() != self.order_id.lower():
            raise BotError("wrong_order", "Check stopped because the order ID differs from the configured ID.")
        number = record.get("orderNumber")
        if number is not None and self.number and str(number) != self.number:
            raise BotError("number", "Check stopped because the order number differs from the configured number.")

    def fetch_handover(self, token: str) -> dict:
        """Only the two date fields enter the order snapshot and notifications."""
        path = f"/eu-north-1/fm/orders/{quote(self.order_id, safe='')}/financeinformation"
        reply = Session().request(urljoin(self.endpoints.api, path), "Estimated handover date request", headers={
            "Authorization": f"Bearer {token}", "Accept": "application/x.fsp.fm.v1+json",
            "Accept-Language": "en-CA", "Content-Type": "application/json",
            # Customer finance component on the Canadian My Order page.
            "X-Frontend-Version": "21.6.0", "X-Consumer-Name": "MO", "X-Component-Name": "FSA",
            "Origin": self.endpoints.site, "Referer": self.page,
        })
        reply.require_ok("Estimated handover date request")
        body = reply.json_object("Estimated handover date request")
        data = body.get("data", body)
        if not isinstance(data, dict) or not data or body.get("errors"):
            raise BotError("delivery_format", "Polestar did not provide valid handover details.")
        self._check_identity(data)
        self.sources["finance"] = body
        info = data.get("handoverInformation")
        if not isinstance(info, dict) or not {"handoverDate", "initialDateText"}.intersection(info):
            raise BotError("delivery_format", "Polestar did not provide valid handover details.")
        result = {}
        for field in ("handoverDate", "initialDateText"):
            value = info.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > 128):
                raise BotError("delivery_format", "Polestar returned an unexpected handover date format.")
            result[field] = (value or "").strip() or None
        if result["handoverDate"]:
            value = result["handoverDate"]
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
                                    r"(?:Z|[+-]\d{2}:?\d{2})?)?", value):
                    raise ValueError
                date.fromisoformat(value[:10])
            except ValueError:
                raise BotError("delivery_format", "The estimated handover date is invalid.") from None
        return result

    def fetch_delivery(self, token, order):
        number = str(order.get("orderNumber") or self.number)
        if not number:
            return None
        lang = str(order.get("languageCode") or "en").lower()
        country = str(order.get("countryCode") or "CA").upper()
        if not re.fullmatch(r"[0-9]+", number) or not re.fullmatch(r"[a-z]{2}_[A-Z]{2}", f"{lang}_{country}"):
            raise BotError("window_path", "Invalid order number or locale. Skipped the delivery window check.")
        path = f"/eu-north-1/order-back/v1/delivery-date/{number}/{lang}_{country}"
        reply = Session().request(urljoin(self.endpoints.api, path), "Delivery window request", headers={
            "Authorization": f"Bearer {token}", "Accept": "application/json",
            "Accept-Language": f"{lang}-{country}", "Content-Type": "application/json",
            "Origin": self.endpoints.site, "Referer": self.page,
        })
        reply.require_ok("Delivery window request")
        body = reply.json_object("Delivery window request")
        data = body.get("data", body)
        if not isinstance(data, dict) or not data or body.get("errors"):
            raise BotError("window_format", "Polestar did not provide a valid delivery window.")
        if data.get("orderNumber") is not None and str(data["orderNumber"]) != number:
            raise BotError("number", "The delivery window belongs to a different order number.")
        self.sources["delivery"] = body
        window = data.get("currentCommunicatedDeliveryTime")
        if window is not None and (not isinstance(window, str) or len(window) > 256):
            raise BotError("window_format", "Polestar returned an unexpected delivery window format.")
        return (window or "").strip() or None

    def supplement(self, token, order):
        """REST failures must never reauthenticate or drop the GraphQL result."""
        self.handover_error = self.delivery_error = None
        try:
            order["handoverInformation"] = self.fetch_handover(token)
        except BotError as exc:
            self.handover_error = BotError(exc.code, exc.message)
        try:
            window = self.fetch_delivery(token, order)
            if window and isinstance(order.get("delivery") or {}, dict):
                order["delivery"] = dict(order.get("delivery") or {}, currentCommunicatedDeliveryTime=window)
        except BotError as exc:
            self.delivery_error = BotError(exc.code, exc.message)

    def _download_query(self) -> str:
        session = Session()
        html = session.request(self.page, "Order page request")
        html.require_ok("Order page request")
        match = re.search(r"""\bsrc\s*=\s*["'](/order/static/index-[\w.-]+\.js)["']""",
                          html.text)
        if not match:
            raise BotError("order_page", "Main script not found. The Polestar order page may have changed.")
        js = session.request(self.endpoints.site + match[1], "Order page script request")
        js.require_ok("Order page script request")
        query = build_query(js.text)
        if not query:
            raise BotError("order_query", "Could not extract the full GetOrderModel query from Polestar.")
        return query

    def get_query(self) -> str:
        self.query_fallback = False
        if self.cache is None:
            return self._download_query()
        try:
            query = self._download_query()
        except BotError as exc:
            try:
                cached = self.cache.read_text(encoding="utf-8")
            except (FileNotFoundError, UnicodeError):
                cached = ""
            if not _valid_query(cached):
                raise BotError(exc.code, exc.message + " No valid cached query is available.",
                               transient=exc.transient) from None
            self.query_fallback = True
            return cached
        atomic_write(self.cache, query)
        return query

    def fetch(self) -> dict:
        self.sources = {}
        query = self.get_query()
        body = json.dumps({
            "operationName": "GetOrderModel",
            "variables": {"request": {"id": self.order_id}},
            "query": query,
        }).encode()
        # A one-off check always starts with a fresh sign-in. Never resubmit the password.
        attempts = (False,) if self.cache is None else (False, True)
        for force_login in attempts:
            token = self.auth.access_token(force_login=force_login)
            response = Session().request(self.endpoints.api, "Order request", body=body, headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {token}",
                "Origin": self.endpoints.site, "Referer": self.page,
            })
            if response.status in (401, 403):
                rejected = f"HTTP {response.status}"
                continue
            if response.status != 400:
                response.require_ok("Order request")
            payload = response.json_object("Order request")
            errors = payload.get("errors") or []
            if not isinstance(errors, list):
                raise BotError("graphql", "The order API returned malformed error details.")
            codes = [
                err["extensions"].get("code") for err in errors
                if isinstance(err, dict) and isinstance(err.get("extensions"), dict)
            ]
            if "UNAUTHENTICATED" in codes or "FORBIDDEN" in codes:
                rejected = "UNAUTHENTICATED" if "UNAUTHENTICATED" in codes else "FORBIDDEN"
                continue
            if "NOT_FOUND" in codes:
                raise BotError("not_found", "Order not found (NOT_FOUND). Check your order ID and account.")
            if errors:
                # Keep server text private and prevent partial responses from replacing a good snapshot.
                raise BotError("graphql", f"The order API returned a GraphQL error (HTTP {response.status}).")
            response.require_ok("Order request")
            data = payload.get("data")
            order = data.get("order") if isinstance(data, dict) else None
            if not isinstance(order, dict) or not order:
                raise BotError("missing_order", "The API response did not contain a valid data.order object.")
            self._check_identity(order)
            self.sources["order"] = payload
            enriched = order.copy()
            self.supplement(token, enriched)
            return dict(payload, data=dict(data, order=enriched))
        if not self.auth.password:
            raise BotError("session_expired", "Polestar rejected the renewal. Sign in again under Account.",
                           block_login=True)
        raise BotError("order_unauthorized",
                       f"The order API denied access ({rejected}). Check your account and order permissions.")
