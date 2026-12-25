"""Synthetic dashboard preview. Do not read configuration or contact any services."""
from datetime import timedelta


def preview(now):
    def date(offset):
        return (now.date() + timedelta(days=offset)).isoformat()

    order = {
        "orderNumber": "00000000",
        "orderConfirmedAt": date(-75),
        "manufacturing": {"vehicleIdentificationNumber": "DEMO0000000000123"},
        "delivery": {"customerEarliestPossibleHandoverDate": date(12),
                     "latestDateToLockOrder": date(-27), "registrationDeadline": date(9),
                     "insuranceDeadline": date(10)},
        "dealerInformation": {"name": "Example Dealer"},
        "paymentDueDate": date(8),
        "payment": {"status": "UNPAID"},
        "insuranceInformation": {"hasInsuranceInformation": False},
        "salesContractDeadline": date(-6),
        "state": dict.fromkeys((
            "isLocked", "hasBeenLockedAtLeastOnce", "salesContractRequested",
            "salesContractReceived", "hasInvoice", "orderPlacedInVista", "isFinancingCompleted",
        ), True) | dict.fromkeys((
            "hasAcceptedHandover", "hasPendingInvoiceRequest", "hasCarDelivered",
            "remarketingOrderConfirmationReceived", "remarketingOrderConfirmationRequested",
            "hasCarArrivedAtDealer", "isSubsidyAllocated", "hasSubsidyHadAnyStatusAtLeastOnce",
            "hasChangedFinancing", "hasChangedExtras", "hasChangedConsumerType",
            "handoverHasBeenAcceptedAtLeastOnce",
        ), False),
    }
    history = []
    for hours, path, before, after in [
        (132, "state.salesContractReceived", False, True),
        (90, "state.isFinancingCompleted", False, True),
        (28, "manufacturing.vehicleIdentificationNumber", None, "DEMO0000000000123"),
        (7, "state.hasInvoice", False, True),
        (2, "delivery.customerEarliestPossibleHandoverDate", date(16), date(12)),
    ]:
        history.append((now - timedelta(hours=hours),
                        [dict(path=path, before=before, after=after, kind="changed", important=True)]))
    return order, history
