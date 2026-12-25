"""Plain text for Telegram and the CLI. The transport handles HTML escaping."""

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DAILY_REPORT_TITLE = "Polestar daily order report"
_NOT_ANNOUNCED = "Not yet announced"

# Keep unknown flags visible when the public order model changes.
_LABELS = {
    "isLocked": "Order locked",
    "salesContractRequested": "Sales contract requested",
    "salesContractReceived": "Sales contract received",
    "hasAcceptedHandover": "Handover confirmed",
    "hasInvoice": "Invoice available",
    "hasPendingInvoiceRequest": "Invoice request pending",
    "hasCarDelivered": "Vehicle delivered",
    "remarketingOrderConfirmationReceived": "Resale order confirmation received",
    "remarketingOrderConfirmationRequested": "Resale order confirmation requested",
    "hasBeenLockedAtLeastOnce": "Order locked at least once",
    "hasCarArrivedAtDealer": "Vehicle arrived at dealer",
    "isSubsidyAllocated": "Subsidy allocated",
    "hasSubsidyHadAnyStatusAtLeastOnce": "Subsidy status recorded",
    "hasChangedFinancing": "Financing changed",
    "hasChangedExtras": "Extras changed",
    "hasChangedConsumerType": "Customer type changed",
    "orderPlacedInVista": "Order placed in Vista",
    "handoverHasBeenAcceptedAtLeastOnce": "Handover confirmed at least once",
    "isFinancingCompleted": "Financing complete",
    "customerEarliestPossibleHandoverDate": "Earliest possible delivery",
    "handoverDate": "Estimated handover date",
    "initialDateText": "Original delivery estimate",
    "currentCommunicatedDeliveryTime": "Current delivery estimate",
    "estimatedDeliveryDate": "Estimated delivery date",
    "estimatedHandoverDate": "Estimated handover date",
    "latestDateToLockOrder": "Order lock deadline",
    "insuranceDeadline": "Insurance deadline",
    "registrationDeadline": "Registration deadline",
    "paymentDueDate": "Payment due date",
    "dueDate": "Due date",
    "salesContractDeadline": "Contract deadline",
    "vehicleDepartedToFinalDeliveryPoint": "Vehicle en route to final delivery location",
    "handoverCompletedAt": "Handover completed at",
    "acceptedHandover": "Confirmed handover",
    "startTime": "Handover start",
    "endTime": "Handover end",
    "timeZone": "Handover time zone",
    "handoverSuggestedAt": "Handover proposed at",
    "suggestedHandoverTimes": "Suggested handover times",
    "start": "Suggested handover start",
    "end": "Suggested handover end",
    "timezone": "Suggested handover time zone",
    "hasMadeInitialHandoverMomentSelection": "Initial handover time selected",
    "vehicleIdentificationNumber": "Vehicle identification number (VIN)",
    "vin": "Vehicle identification number (VIN)",
    "manufacturingMonth": "Production month",
    "registrationNumber": "Registration number",
    "registrationDate": "Registration date",
    "dealerInformation": "Dealer details",
    "financingStatus": "Financing status",
    "financingOption": "Financing option",
    "salesInvoice": "Sales invoice",
    "invoices": "Invoices",
    "allInvoices": "All invoices",
    "payment": "Payment",
    "amountPaid": "Amount paid",
    "finalPaymentAmount": "Final payment amount",
    "price": "Price",
    "priceBreakdown": "Price breakdown",
    "orderContent": "Vehicle configuration",
    "modelCode": "Model code",
    "modelYear": "Model year",
    "salesExtraId": "Extra ID",
    "hasSignedPurchaseAgreement": "Purchase agreement signed",
    "paymentInformationHasBeenRead": "Payment information read",
    "deliveryInformationHasBeenRead": "Delivery information read",
    "protectionInformationHasBeenRead": "Protection information read",
    "extrasInformationHasBeenRead": "Extras information read",
    "termsAndConditionsInformationHasBeenRead": "Terms and conditions read",
    "orderNumber": "Order number",
}

_STATUSES = {
    "PENDING": "Pending", "APPROVED": "Approved", "DECLINED": "Declined", "REJECTED": "Rejected",
    "IN_PROGRESS": "In progress", "COMPLETED": "Completed", "CANCELLED": "Cancelled",
    "UNPAID": "Unpaid", "PAID": "Paid", "PARTIALLY_PAID": "Partially paid",
    "PAYMENT_DUE": "Payment due", "OVERDUE": "Overdue",
}


def label(path: str) -> str:
    parts = re.sub(r"\[\d+\]", "", path).split(".")
    for part in reversed(parts):
        if part in _LABELS:
            return _LABELS[part]
    return "Order status" if parts[0] == "state" else "Order field"


def value_text(value) -> str:
    if value is None:
        return "Null"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return "Empty list" if not value else "List"
    if isinstance(value, dict):
        return "Empty object" if not value else "Object"
    if value == "":
        return "Empty string"
    text = " ".join(str(value).splitlines())
    if text in _STATUSES:
        return f"{_STATUSES[text]} ({text})"
    # Even if temporary URL filtering is disabled, do not forward URL credentials.
    if text.lower().startswith(("http://", "https://", "/")):
        text = re.sub(r"[?#].*", " (parameters hidden)", text)
        text = re.sub(r"(?<=//)[^/]*@", "", text)
    return text


_WINDOW_PATH = "delivery.currentCommunicatedDeliveryTime"
_ESTIMATE_PATHS = (
    "handoverInformation.handoverDate", "delivery.handoverInformation.handoverDate",
    "delivery.estimatedDeliveryDate", "delivery.estimatedHandoverDate",
    "estimatedDeliveryDate", "estimatedHandoverDate",
    _WINDOW_PATH,
    "handoverInformation.initialDateText", "delivery.handoverInformation.initialDateText",
)
_EARLIEST_PATH = "delivery.customerEarliestPossibleHandoverDate"
_MONTH_NAMES = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
_MONTHS = {
    key.lower(): number for number, name in enumerate(_MONTH_NAMES, 1) for key in (name, name[:3])
}
_MONTH_PARTS = {"early": "Early ", "mid": "Mid-", "late": "Late "}


def is_order_event(value):
    """An internal event can appear in the original estimate text field."""
    return isinstance(value, str) and value.lstrip().upper().startswith("POMS:")


def _delivery_date(value) -> str | None:
    """An estimate is a calendar day or a period, never a booking instant."""
    if not isinstance(value, str) or not value.strip() or is_order_event(value):
        return None
    text = " ".join(value.split())
    # Keep the source day even for .NET end-of-day values with seven fractional digits.
    iso = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
                       r"(?:Z|[+-]\d{2}:?\d{2})?)?", text)
    if iso:
        try:
            return date.fromisoformat(iso[1]).isoformat()
        except ValueError:
            return None
    period = re.fullmatch(r"(early|mid|late)(?: (?:in )?|-)([a-z]+)\.?(?:,? (\d{4}))?",
                          text.lower())
    if period and period[2] in _MONTHS:
        year = f" {period[3]}" if period[3] else ""
        month = _MONTH_NAMES[_MONTHS[period[2]] - 1]
        return f"{_MONTH_PARTS[period[1]]}{month}{year}"
    english = re.fullmatch(r"([a-z]+)\.?(?: (\d{1,2})(?:st|nd|rd|th)?)?(?:,? (\d{4}))?",
                           text.lower())
    if english and english[1] in _MONTHS:
        month, day, year = _MONTHS[english[1]], english[2], english[3]
        if not day:
            return _MONTH_NAMES[month - 1] + (f" {year}" if year else "")
        try:
            # A leap year permits February 29 when the source omits the year.
            parsed = date(int(year or 2000), month, int(day))
        except ValueError:
            return None
        return parsed.isoformat() if year else f"{_MONTH_NAMES[month - 1]} {parsed.day}"
    # Preserve ranges and other localized periods without choosing a day.
    return value_text(text)


def _estimate(order: dict, *, date_stale=False, window_stale=False) -> str | None:
    for path in _ESTIMATE_PATHS:
        estimate = _delivery_date(_get(order, path))
        if estimate:
            # The exact date and the delivery window are fetched independently.
            if ((date_stale and path.startswith("handoverInformation."))
                    or (window_stale and path == _WINDOW_PATH)):
                return estimate + " (last known)"
            return estimate
    return "Temporarily unavailable" if date_stale or window_stale else None


def delivery_dates(order: dict) -> tuple[str | None, str | None]:
    """Return the best published estimate and the independent earliest possible day."""
    return _estimate(order), _delivery_date(_get(order, _EARLIEST_PATH))


def change_value(path: str, value) -> str:
    if path in _ESTIMATE_PATHS or path == _EARLIEST_PATH:
        return _delivery_date(value) or _NOT_ANNOUNCED
    return value_text(value)


def change_line(change: dict) -> str:
    path = change["path"]
    before = "Not provided" if change["kind"] == "added" else change_value(path, change["before"])
    after = "Removed" if change["kind"] == "removed" else change_value(path, change["after"])
    delta = f"{before} → {after}" if before != after else "Updated"
    return f"• {label(path)} ({path}) {delta}"


_ARRIVAL = "state.hasCarArrivedAtDealer"


def arrival_text(flag) -> str:
    return "At dealer" if flag is True else "Not at dealer" if flag is False else "Unknown"


def _dealer(order):
    name = _get(order, "dealerInformation.name")
    return " · " + value_text(name) if isinstance(name, str) and name.strip() else ""


def change_messages(order_number: str, changes: list[dict], *, previous=None, current=None,
                    date_stale=False, previous_date_stale=False, window_stale=False) -> list[str]:
    """Put a short, standalone notification ahead of general order changes."""
    messages = []
    other = []
    date_changes = []
    arrival = None
    for c in changes:
        if c["path"] == _ARRIVAL:
            arrival = c
        elif c["path"] in _ESTIMATE_PATHS:
            date_changes.append(c)
        else:
            other.append(c)

    highlights, fields = [], []
    if date_changes:
        if previous is not None and current is not None:
            old, new = _estimate(previous), _estimate(current)
        else:
            old = _delivery_date(date_changes[0]["before"])
            new = _delivery_date(date_changes[0]["after"])
        if old != new:
            if previous_date_stale and not old:
                old = "Temporarily unavailable"
            if (date_stale or window_stale) and current is not None:
                new = _estimate(current, date_stale=date_stale, window_stale=window_stale)
            highlights.append(f"📅 Estimated delivery · {old or _NOT_ANNOUNCED} → {new or _NOT_ANNOUNCED}")
            fields.extend(c["path"] for c in date_changes)
        else:
            other.extend(c for c in date_changes if change_value(c["path"], c["before"]) !=
                         change_value(c["path"], c["after"]))
    if arrival:
        old, new = arrival_text(arrival["before"]), arrival_text(arrival["after"])
        if old != new:
            highlights.append(f"🚗 Dealer arrival · {old} → {new}{_dealer(current)}")
            fields.append(_ARRIVAL)
    if highlights:
        title = ("Vehicle arrived at dealer" if arrival and arrival["after"] is True else
                 "Dealer arrival updated" if _ARRIVAL in fields else "Delivery estimate updated")
        if current is not None:
            if _ARRIVAL not in fields:
                status = arrival_text(_get(current, _ARRIVAL))
                highlights.append(f"🚗 Dealer arrival · {status}{_dealer(current)}")
            if fields == [_ARRIVAL]:
                estimate = _estimate(current, date_stale=date_stale, window_stale=window_stale)
                highlights.append("📅 Estimated delivery · " + (estimate or _NOT_ANNOUNCED))
        messages.append("\n".join([f"🔴 {title} · Order {order_number}", *highlights,
                                    "Fields · " + ", ".join(fields)]))
    for important, title in ((True, "🔴 Important changes"), (False, "🟡 Other changes")):
        lines = [change_line(c) for c in other if c["important"] == important]
        if lines:
            messages.append("\n".join([f"{title} · Order {order_number}", *lines]))
    return messages


def _get(order: dict, *paths: str):
    for path in paths:
        value = order
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if value is not None and value != "":
            return value
    return None


def slot_text(slot: dict) -> str:
    """Respect the booking's time zone. Never infer a zone for a naive time."""
    zone = _get(slot, "timezone", "timeZone")
    values = [_get(slot, "start", "startTime"), _get(slot, "end", "endTime")]
    rendered = []
    for value in values:
        if not value:
            continue
        text = value_text(value)
        if isinstance(zone, str) and "T" in text:
            try:
                moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if moment.tzinfo is not None:
                    text = moment.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M %Z")
            except (ValueError, OverflowError, ZoneInfoNotFoundError):
                pass
        rendered.append(text)
    time = " to ".join(rendered) or _NOT_ANNOUNCED
    return f"{time} ({value_text(zone)})" if zone else time


def suggestions(order: dict) -> list[dict]:
    slots = _get(order, "handoverBooking.suggestedHandoverTimes")
    if not isinstance(slots, list):
        return []
    return [s for s in slots if isinstance(s, dict) and s.get("start")]


def deadlines(order: dict) -> dict:
    return {
        "Order lock": _get(order, "delivery.latestDateToLockOrder"),
        "Payment": _get(order, "paymentDueDate", "paymentInformation.dueDate"),
        "Contract": order.get("salesContractDeadline"),
        "Insurance": _get(order, "delivery.insuranceDeadline"),
        "Registration": _get(order, "delivery.registrationDeadline"),
    }


def todos(order: dict, now: datetime) -> list[str]:
    if _get(order, "state.hasCarDelivered") is True:
        return []
    items = []
    limits = deadlines(order)

    def remind(key, action):
        cutoff = value_text(limits[key])
        try:
            moment = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
            if moment.tzinfo is not None:
                moment = moment.astimezone(now.tzinfo)
                cutoff = moment.strftime("%Y-%m-%d %H:%M %Z")
            if moment.date() == now.date():
                cutoff = "today, " + cutoff
        except (ValueError, OverflowError):
            pass
        items.append(f"{action} ({key} deadline {cutoff})")

    if limits["Order lock"] and _get(order, "state.isLocked") is False:
        remind("Order lock", "Review your vehicle configuration before the order locks")
    if (limits["Contract"] and _get(order, "state.salesContractRequested") is True
            and _get(order, "state.salesContractReceived") is False
            and order.get("hasSignedPurchaseAgreement") is not True
            and order.get("salesContractNeeded") is not False):
        remind("Contract", "Check whether you need to sign or submit the sales contract")
    payment = str(_get(order, "payment.status") or "").upper()
    if limits["Payment"] and payment in {"UNPAID", "PARTIALLY_PAID", "PAYMENT_DUE", "OVERDUE"}:
        remind("Payment", "Review the outstanding balance")
    if limits["Insurance"] and _get(order, "insuranceInformation.hasInsuranceInformation") is False:
        remind("Insurance", "Check which insurance details are missing")
    if (limits["Registration"]
            and _get(order, "registrationInformation.hasSelectedRegistrationType") is False):
        remind("Registration", "Review the registration options")
    if (suggestions(order) and _get(order, "state.hasAcceptedHandover") is False
            and not order.get("acceptedHandover")
            and order.get("hasMadeInitialHandoverMomentSelection") is not True):
        items.append("Review the available handover slots")
    return items


def _summary(history: list[tuple[datetime, list[dict]]]) -> list[str]:
    # The caller selects the last 24 elapsed hours, including on DST changes.
    by_path = {}
    for _, changes in history:
        for change in changes:
            by_path.setdefault(change["path"], []).append(change)
    if not by_path:
        return ["No changes detected"]
    lines = []
    for events in by_path.values():
        last = events[-1]
        icon = "🔴" if any(c["important"] for c in events) else "🟡"
        if len(events) == 1:
            text = change_line(last).removeprefix("• ")
        else:
            path = last["path"]
            final = "Removed" if last["kind"] == "removed" else change_value(path, last["after"])
            text = f"{label(path)} ({path}) changed {len(events)} times · Now {final}"
        lines.append(f"{icon} {text}")
    return lines


def daily_report(order_number: str, order: dict, history: list[tuple[datetime, list[dict]]],
                 now: datetime, title: str = DAILY_REPORT_TITLE, *,
                 date_stale=False, window_stale=False) -> str:
    def show(value):
        return _NOT_ANNOUNCED if value is None else value_text(value)

    vin = _get(order, "manufacturing.vehicleIdentificationNumber", "manufacturing.vin",
               "manufacturing.VIN", "vin")
    estimate = _estimate(order, date_stale=date_stale, window_stale=window_stale)
    earliest = _delivery_date(_get(order, _EARLIEST_PATH))
    finance = _get(order, "financingStatus",
                   "personalFinanceInformation.financeApplication.financingStatus")
    lines = [
        f"{title} · {now:%Y-%m-%d %H:%M %Z}",
        f"📅 Estimated delivery · {show(estimate)}",
        f"🚗 Dealer arrival · {arrival_text(_get(order, _ARRIVAL))}{_dealer(order)}",
        f"Order number · {order_number}",
        f"VIN · {show(vin)}",
        f"Earliest possible delivery · {show(earliest)}",
    ]
    if finance is not None:
        lines.append(f"Financing status · {show(finance)}")
    accepted = order.get("acceptedHandover")
    if accepted and (not isinstance(accepted, dict) or _get(accepted, "startTime", "start")):
        booking = slot_text(accepted) if isinstance(accepted, dict) else value_text(accepted)
        lines.append(f"Confirmed handover · {booking}")
    lines.append("\nSuggested handover times")
    lines.extend([f"• {slot_text(slot)}" for slot in suggestions(order)] or ["No times suggested yet"])

    lines.append("\nOrder status")
    state = order.get("state")
    if isinstance(state, dict) and state:
        for field, flag in state.items():
            icon = "✅" if flag is True else "⬜" if flag is False else "❔"
            lines.append(f"{icon} {label('state.' + field)} ({field})")
    else:
        lines.append("No status information available")

    lines.append("\nDeadlines")
    lines.extend(f"• {name} · {show(date)}" for name, date in deadlines(order).items())
    items = todos(order, now)
    if items:
        lines.append("\nTo-do list")
        lines.extend(f"• {item}" for item in items)
    lines.append("\nChanges in the last 24 hours")
    lines.extend(_summary(history))
    return "\n".join(lines)
