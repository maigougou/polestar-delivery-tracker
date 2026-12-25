import json
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from polestar_bot.diff import DEFAULT_IGNORE, compare, flatten
from polestar_bot.report import (
    change_messages, daily_report, deadlines, label, slot_text, suggestions, todos,
)


class DiffTests(unittest.TestCase):
    def test_first_snapshot_and_unchanged(self):
        order = {"state": {"hasCarDelivered": False}}
        self.assertEqual(compare(None, order), [])
        self.assertEqual(compare(order, order), [])
        self.assertEqual(change_messages("123", []), [])

    def test_boolean_change_type_and_unknown_state_flag(self):
        old = {"state": {"hasCarArrivedAtDealer": False, "futureFlag": True}}
        new = {"state": {"hasCarArrivedAtDealer": True, "futureFlag": 1}}
        changes = compare(old, new)
        self.assertEqual(len(changes), 2)
        self.assertTrue(all(c["important"] for c in changes))
        message, other = change_messages("123", changes)
        self.assertIn("🔴 Vehicle arrived at dealer", message)
        self.assertIn("Not at dealer → At dealer", message)
        self.assertIn("state.hasCarArrivedAtDealer", message)
        self.assertNotIn("state.hasCarArrivedAtDealer", other)
        self.assertIn("state.futureFlag", other)

    def test_date_changes_and_financing(self):
        paths = {
            "delivery": {"customerEarliestPossibleHandoverDate": "2038-03-04"},
            "acceptedHandover": {"startTime": "2038-03-04T15:00:00Z"},
            "personalFinanceInformation": {"financeApplication": {"financingStatus": "APPROVED"}},
            "financingStatus": "APPROVED",
        }
        old = {"delivery": {"customerEarliestPossibleHandoverDate": "2038-03-03"}}
        changes = compare(old, paths)
        self.assertEqual(len(changes), 4)
        self.assertTrue(all(c["important"] for c in changes))
        self.assertIn("2038-03-03 → 2038-03-04", change_messages("123", changes)[0])

    def test_invoice_new_time_and_first_vin(self):
        old = {"salesInvoice": None, "handoverBooking": {"suggestedHandoverTimes": []}}
        order = {
            "manufacturing": {"vehicleIdentificationNumber": "VIN123"},
            "salesInvoice": {"documentId": "doc-123"},
            "handoverBooking": {"suggestedHandoverTimes": [{"start": "2038-03-10"}]},
        }
        changes = compare(old, order)
        self.assertEqual(len(changes), 3)
        self.assertTrue(all(c["important"] for c in changes))
        changed = dict(order, manufacturing={"vehicleIdentificationNumber": "VIN456"})
        self.assertFalse(compare(order, changed)[0]["important"])

    def test_default_ignores_and_signed_links_without_mutation(self):
        for key in ("X-Amz-Signature", "X-Goog-Signature", "sig", "timestamp", "ts", "token"):
            with self.subTest(key=key):
                old = {"version": 1, "pricesAreUpdating": True, "url": f"https://x/a?{key}=old"}
                new = {"version": 2, "pricesAreUpdating": False, "url": f"https://x/a?{key}=new"}
                self.assertEqual(compare(old, new), [])
                self.assertEqual(len(compare(old, new, ())), 3)
                self.assertIn("new", new["url"])
                new["url"] = f"https://x/b?{key}=new"
                change, = compare(old, new)
                self.assertEqual(change["after"], "https://x/b")
        self.assertTrue(compare({"url": "https://x?model=1"}, {"url": "https://x?model=2"}))

    def test_custom_ignores_apply_to_whole_subtrees_and_indices(self):
        order = {
            "list": [{"name": "p", "version": 4}, {"name": "q", "start": None}],
            "dealer": {"address": "private"},
            "fullName": "Q",
            "keep": True,
        }
        ignore = DEFAULT_IGNORE + ("dealer", "list[*].name", "fullNam?")
        self.assertEqual(flatten(order, ignore), {"list[1].start": None, "keep": True})

    def test_added_removed_null_and_grouped_messages(self):
        changes = compare({"removed": None}, {"added": None, "state": {"hasInvoice": True}})
        self.assertEqual([(c["path"], c["kind"]) for c in changes], [
            ("added", "added"), ("removed", "removed"), ("state.hasInvoice", "added"),
        ])
        red, yellow = change_messages("123", changes)
        self.assertIn("🔴", red)
        self.assertIn("🟡", yellow)
        self.assertIn("Not provided → Null", yellow)
        self.assertIn("Null → Removed", yellow)

    def test_credentials_and_private_fields(self):
        order = {
            "password": "SENSITIVE", "accessToken": "SENSITIVE", "refresh_token": "SENSITIVE",
            "consumer": {"ssn": "SENSITIVE", "email": "SENSITIVE"},
            "paymentInformation": {"accountNumber": "SENSITIVE"},
        }
        changes = compare({}, order)
        self.assertEqual(len(changes), 3)
        self.assertNotIn("SENSITIVE", json.dumps(changes))
        messages = change_messages("123", compare({}, {"url": "https://x/b?token=SENSITIVE"}, ()))
        self.assertNotIn("SENSITIVE", str(messages))


class ReportTests(unittest.TestCase):
    now = datetime(2037, 12, 15, 8, tzinfo=ZoneInfo("America/Toronto"))

    def test_all_state_labels(self):
        fields = """
            isLocked salesContractRequested salesContractReceived hasAcceptedHandover
            hasInvoice hasPendingInvoiceRequest hasCarDelivered remarketingOrderConfirmationReceived
            remarketingOrderConfirmationRequested hasBeenLockedAtLeastOnce hasCarArrivedAtDealer
            isSubsidyAllocated hasSubsidyHadAnyStatusAtLeastOnce hasChangedFinancing hasChangedExtras
            hasChangedConsumerType orderPlacedInVista handoverHasBeenAcceptedAtLeastOnce
            isFinancingCompleted
        """.split()
        self.assertEqual(len({label("state." + field) for field in fields}), 19)

    def test_empty_report_no_invented_todos(self):
        order = {"state": None, "paymentDueDate": "2037-12-15", "delivery": None}
        report = daily_report("123", order, [], self.now)
        self.assertIn("Not yet announced", report)
        self.assertIn("No changes detected", report)
        self.assertNotIn("To-do list", report)
        self.assertEqual(todos({"state": {"isLocked": False}}, self.now), [])

    def test_status_with_real_model_field_names_and_history(self):
        order = {
            "state": {"isLocked": False, "hasCarArrivedAtDealer": True},
            "manufacturing": {"vehicleIdentificationNumber": "VIN123"},
            "delivery": {
                "customerEarliestPossibleHandoverDate": "2037-12-22",
                "latestDateToLockOrder": "2037-12-15",
                "insuranceDeadline": "2037-12-18", "registrationDeadline": "2037-12-19",
            },
            "paymentInformation": {"dueDate": "2037-12-16"},
            "salesContractDeadline": "2037-12-17",
            "acceptedHandover": {"startTime": "2037-12-23T17:00:00Z", "timeZone": "America/Toronto"},
            "handoverBooking": {"suggestedHandoverTimes": [
                {"start": "2037-12-22T16:00:00Z", "end": "2037-12-22T16:30:00Z",
                 "timezone": "America/Toronto"},
            ]},
        }
        changes = compare({"x": 0}, {"x": 1})
        report = daily_report("123", order, [(self.now, changes)], self.now, title="Order status")
        for text in ("Order status", "Order number · 123", "VIN123", "Earliest possible delivery · 2037-12-22",
                     "11:00 EST", "11:30 EST", "12:00 EST", "⬜ Order locked", "✅ Vehicle arrived at dealer",
                     "Review your vehicle configuration before the order locks", "today, 2037-12-15", "0 → 1"):
            self.assertIn(text, report)
        self.assertEqual(len(deadlines(order)), 5)
        for deadline in deadlines(order).values():
            self.assertIn(deadline, report)

    def test_todos_require_evidence_and_respect_completion(self):
        order = {
            "state": {"salesContractRequested": True, "salesContractReceived": False,
                      "hasAcceptedHandover": False},
            "handoverBooking": {"suggestedHandoverTimes": [{"start": "2037-12-16"}]},
            "salesContractDeadline": "2037-12-16",
            "paymentDueDate": "2037-12-17", "payment": {"status": "UNPAID"},
            "delivery": {"insuranceDeadline": "2037-12-18", "registrationDeadline": "2037-12-19"},
            "insuranceInformation": {"hasInsuranceInformation": False},
            "registrationInformation": {"hasSelectedRegistrationType": False},
        }
        self.assertEqual(len(todos(order, self.now)), 5)
        order["hasSignedPurchaseAgreement"] = True
        order["payment"]["status"] = "PAID"
        order["hasMadeInitialHandoverMomentSelection"] = True
        self.assertEqual(len(todos(order, self.now)), 2)
        order["state"]["hasCarDelivered"] = True
        self.assertEqual(todos(order, self.now), [])

    def test_slot_timezones_and_malformed_optional_data(self):
        self.assertIn("10:00 EDT", slot_text({
            "startTime": "2038-07-14T14:00:00Z", "timeZone": "America/Toronto",
        }))
        self.assertIn("14:00", slot_text({"start": "2037-12-01T14:00:00Z", "timezone": "X/Y"}))
        self.assertEqual(suggestions({"handoverBooking": {"suggestedHandoverTimes": [None]}}), [])

    def test_summary_retains_changes_that_reverted(self):
        a, b = {"state": {"isLocked": False}}, {"state": {"isLocked": True}}
        history = [(self.now, compare(a, b)), (self.now, compare(b, a))]
        self.assertIn("changed 2 times · Now No", daily_report("123", a, history, self.now))


if __name__ == "__main__":
    unittest.main()
