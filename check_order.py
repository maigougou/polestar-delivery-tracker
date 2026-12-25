#!/usr/bin/env python3
"""One read-only Polestar order check. No server, credentials file or Telegram."""
import argparse
import getpass
import json
import re
import sys
import warnings
from datetime import date
from uuid import UUID

from polestar_bot.api import OrderClient
from polestar_bot.errors import BotError


def example():
    """Never contact a service or load private configuration for a demo."""
    return {
        "handoverInformation": {"handoverDate": "2030-03-25T23:59:59.9999999+00:00"},
        "delivery": {"currentCommunicatedDeliveryTime": "Late in March",
                     "vehicleDepartedToFinalDeliveryPoint": True},
        "state": {"hasCarArrivedAtDealer": False, "hasCarDelivered": False,
                  "hasAcceptedHandover": False},
    }


def prompt(label):
    print(label, end=" ", file=sys.stderr, flush=True)
    return input().strip()


def query():
    print("Only use an order linked to your own Polestar ID.", file=sys.stderr)
    raw = prompt("Order UUID (from the order page or request payload):")
    try:
        order_id = str(UUID(raw))
    except ValueError:
        raise BotError("id", "Enter the order UUID, not a VIN or order number.") from None
    number = prompt("Numeric order number (optional, Enter to skip):")
    if number and not re.fullmatch(r"[0-9]+", number):
        raise BotError("number", "The order number must contain digits only.")
    email = prompt("Polestar ID email:")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", email):
        raise BotError("email", "Check your email address.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Polestar ID password (hidden): ")
    if not password:
        raise BotError("password", "A password is required.")
    client = OrderClient(email, password, order_id, None, number=number)
    order = client.fetch()["data"]["order"]
    if not order.get("id") and not (number and str(order.get("orderNumber")) == number):
        raise BotError("identity", "The response did not identify your order.")
    notes = [err.message for err in (client.handover_error, client.delivery_error) if err]
    if not (order.get("orderNumber") or number):
        notes.append("No order number available. Could not request the delivery window.")
    return summary(order, private=(email, password, order_id, number)), notes


def summary(order, private=()):
    """Allowlist delivery data. Reject malformed or credential-like text."""
    def text(value, pattern):
        if not isinstance(value, str) or len(value) > 128 or not value.isprintable():
            return None
        value = value.strip()
        if any(secret and secret.casefold() in value.casefold() for secret in private):
            return None
        if re.fullmatch(pattern, value):
            return value
        return None

    def date_text(value):
        value = text(value, r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}"
                     r"(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?)?")
        if value:
            try:
                date.fromisoformat(value[:10])
                return value
            except ValueError:
                pass
        return None

    def flag(value):
        return value if type(value) is bool else None

    def section(key):
        value = order.get(key)
        return value if isinstance(value, dict) else {}

    state = section("state")
    delivery = section("delivery")
    date_hint = date_text(section("handoverInformation").get("handoverDate"))
    window = text(delivery.get("currentCommunicatedDeliveryTime"), r"[A-Za-z0-9., /–—-]+")
    if window:
        # Accept English periods and date ranges, never free-form service messages.
        period = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
                  r"aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
                  r"q[1-4]|weeks?|months?|[0-9]{4}")
        allowed = period + r"|[0-9]{1,2}(?:st|nd|rd|th)?|early|mid|late|in|to|of|end|beginning|the|and|between|from"
        words = re.findall(r"[a-z0-9]+", window.lower())
        if not any(re.fullmatch(period, w) for w in words) or not all(re.fullmatch(allowed, w) for w in words):
            window = None
    booking = section("acceptedHandover")
    accepted = flag(state.get("hasAcceptedHandover"))
    return {
        "estimated_date": date_hint[:10] if date_hint else None,
        "delivery_window": window,
        "departed_for_final_delivery": flag(delivery.get("vehicleDepartedToFinalDeliveryPoint")),
        "arrived_at_dealer": flag(state.get("hasCarArrivedAtDealer")),
        "delivered": flag(state.get("hasCarDelivered")),
        "earliest_handover": date_text(delivery.get("customerEarliestPossibleHandoverDate")),
        "appointment_accepted": accepted,
        "appointment_start": date_text(booking.get("startTime")) if accepted else None,
        "appointment_zone": (text(booking.get("timeZone"), r"(?:UTC|GMT|[A-Z]{2,5}|[A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+)")
                             if accepted else None),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Use synthetic data without a connection")
    parser.add_argument("--json", action="store_true", help="Print a limited delivery summary as JSON")
    args = parser.parse_args(argv)
    try:
        result, notes = (summary(example()), []) if args.demo else query()
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        print("\nCancelled. Use an interactive terminal with password masking.", file=sys.stderr)
        return 1
    except BotError as error:
        print(error.message, file=sys.stderr)
        return 1
    except Exception:
        print("Could not read this order. Check the order page in your browser.", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"demo": args.demo, **result, "warnings": notes}, indent=2))
    else:
        print("\nPolestar delivery" + ("  |  DEMO" if args.demo else ""))
        for name, value in result.items():
            display = {True: "Yes", False: "No", None: "Unknown"}.get(value, value)
            print(f"{name.replace('_', ' ').capitalize():<31} {display}")
        for note in notes:
            print("Warning:", note, file=sys.stderr)
        print("\nAn estimated date does not confirm a pickup appointment.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
