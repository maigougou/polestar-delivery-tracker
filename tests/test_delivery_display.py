"""Delivery estimates, appointments and the one-time upgrade of a cached order."""
from datetime import datetime
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from polestar_bot.config import Config
from polestar_bot.auth import Response
from polestar_bot.errors import BotError
from polestar_bot.monitor import Monitor
from polestar_bot.diff import compare
from polestar_bot.report import change_messages, daily_report, delivery_dates
from polestar_bot.storage import save, files
from polestar_bot.web import dashboard
from tests.test_handover import HANDOVER


def response(dates=None):
    order = {"orderNumber": "1234", "delivery": {"customerEarliestPossibleHandoverDate": ""},
             "acceptedHandover": {"startTime": None, "endTime": None, "timeZone": ""}}
    if dates is not None:
        order["handoverInformation"] = dates
    return {"data": {"order": order}}


class DeliveryDisplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(Path(tmp.name), "id", "1234", token="mock-bot", chat="9000")
        self.bot = Monitor(self.cfg)
        self.store = self.bot.store
        self.token_file = self.cfg.data_dir / "tokens.json"
        save(self.token_file, {"access_token": "mock-token", "expires_at": time.time() + 3000})
        with self.store.edit() as state:
            state["web_account"] = dict(email="", connected=True, monitoring=True)
            self.store.commit(state, self.bot.now(), response(), [])
        self.no_live = patch("polestar_bot.auth.Session.request", side_effect=AssertionError("network"))
        self.no_live.start()
        self.addCleanup(self.no_live.stop)
        delivery = patch.object(self.bot.client, "fetch_delivery", return_value=None)
        delivery.start()
        self.addCleanup(delivery.stop)

    def page(self):
        return dashboard(self.cfg, self.store, self.bot.now(), setup=True)

    def test_upgrade_with_active_session_sets_only_an_estimate_once(self):
        snapshot, = files(self.store.snaps)
        original = snapshot.read_bytes()
        last = self.page()["last"]
        with patch.object(self.bot.client, "fetch_handover", return_value=HANDOVER) as query:
            self.bot.backfill_handover()
            self.bot.backfill_handover()
        query.assert_called_once_with("mock-token")
        page = self.page()
        self.assertEqual(page["estimate"], "2037-12-21")
        self.assertIsNone(page["earliest"])
        self.assertIsNone(page["accepted"])
        self.assertEqual(page["last"], last)
        self.assertEqual(page["changes"], [])
        self.assertFalse(self.store.load().get("outbox"))
        self.assertEqual(snapshot.read_bytes(), original)
        self.bot.report()
        report = self.store.load()["outbox"][0]
        self.assertIn("Estimated delivery · 2037-12-21", report)
        self.assertIn("Earliest possible delivery · Not yet announced", report)
        self.assertNotIn("23:59", report)
        self.assertNotIn("Confirmed handover · Not yet announced", report)
        with patch.object(self.bot.client, "fetch", return_value=response(HANDOVER)):
            self.assertEqual(self.bot.check(), [])
        self.assertNotIn("handover_seed", self.store.load())
        self.assertEqual(self.page()["estimate"], "2037-12-21")

    def test_no_login_for_expired_session_and_no_sync_when_paused(self):
        with patch.object(self.bot.client, "fetch_handover") as query:
            with self.store.edit() as state:
                state["web_account"]["monitoring"] = False
            self.bot.backfill_handover()
            with self.store.edit() as state:
                state["web_account"]["monitoring"] = True
            save(self.token_file, {"access_token": "old", "expires_at": 0})
            with self.assertLogs(level="WARNING"):
                self.bot.backfill_handover()
            query.assert_not_called()

    def test_upgrade_can_renew_an_active_session_but_never_sign_in(self):
        self.bot.client.auth.password = "never-use"
        save(self.token_file, {"access_token": "old", "expires_at": 0, "refresh_token": "mock-refresh"})
        metadata = Response(200, None, '{"token_endpoint":"https://polestarid.eu.polestar.com/token"}')
        with patch.object(self.bot.client.auth, "_authorize", side_effect=AssertionError("login")), \
                patch.object(self.bot.client, "fetch_handover", return_value=HANDOVER) as query, \
                patch("polestar_bot.auth.Session.request", side_effect=[
                    metadata, Response(400, None, "{}"),
                    metadata, Response(200, None, '{"access_token":"new","refresh_token":"next"}')
                ]) as renewal:
            with self.assertLogs(level="WARNING"):
                self.bot.backfill_handover()
            query.assert_not_called()
            self.bot.backfill_handover()
            self.assertEqual(renewal.call_args.kwargs["form"]["grant_type"], "refresh_token")
            query.assert_called_once_with("new")
            self.assertEqual(self.page()["estimate"], "2037-12-21")

    def test_temporary_failure_and_actual_reschedule(self):
        with patch.object(self.bot.client, "fetch", return_value=response(HANDOVER)):
            self.assertEqual(self.bot.check(), [])
        self.bot.client.handover_error = BotError("failed", "Could not retrieve delivery date.")
        with patch.object(self.bot.client, "fetch", side_effect=lambda: response()):
            for _ in range(2):
                self.assertEqual(self.bot.check(), [])
        self.assertEqual(self.page()["estimate"], "2037-12-21")
        self.assertEqual(len(self.store.load()["outbox"]), 1)
        self.assertTrue(self.page()["errors"])
        self.bot.client.handover_error = None
        new = dict(HANDOVER, handoverDate="2037-12-23T00:00:00Z")
        with patch.object(self.bot.client, "fetch", return_value=response(new)):
            self.bot.check()
        change, = self.page()["changes"]
        self.assertTrue(change["important"])
        self.assertEqual((change["before"], change["after"]), ("2037-12-21", "2037-12-23"))
        warning, priority, recovery = self.store.load()["outbox"]
        self.assertIn("Could not retrieve delivery date", warning)
        self.assertIn("2037-12-21 → 2037-12-23", priority)
        self.assertIn("Recovered", recovery)
        self.assertFalse(self.page()["errors"])

    def test_first_estimate_after_failure_is_announced_before_recovery(self):
        with self.store.edit() as state:
            state.pop("latest")
        self.bot.client.handover_error = BotError("failed", "Could not retrieve delivery date.")
        with patch.object(self.bot.client, "fetch", side_effect=lambda: response()):
            self.bot.check(status=True)
        self.bot.report()
        messages = self.store.load()["outbox"]
        self.assertTrue(any(text.startswith("⚠️ Could not retrieve delivery date") for text in messages))
        for text in messages[-2:]:
            self.assertEqual(text.splitlines()[1], "📅 Estimated delivery · Temporarily unavailable")
        self.bot.client.handover_error = None
        with patch.object(self.bot.client, "fetch", side_effect=lambda: response(HANDOVER)):
            self.bot.check()
            self.bot.check()
        priority, recovery = self.store.load()["outbox"][len(messages):]
        self.assertIn("Temporarily unavailable → 2037-12-21", priority)
        self.assertIn("Dealer arrival · Unknown", priority)
        self.assertIn("Recovered", recovery)

    def test_arrival_alert_and_report_distinguish_missing_stale_and_live_dates(self):
        for dates, period, stale, expected in (
            (None, None, {}, "Not yet announced"),
            (None, None, {"date_stale": True}, "Temporarily unavailable"),
            ({"initialDateText": None, "handoverDate": None}, None,
             {"date_stale": True}, "Temporarily unavailable"),
            (HANDOVER, None, {"date_stale": True}, "2037-12-21 (last known)"),
            (None, "Late in December", {"date_stale": True}, "Late December"),
            (None, "Late in December", {"window_stale": True}, "Late December (last known)"),
            (HANDOVER, "Late in December", {"window_stale": True}, "2037-12-21"),
            (None, "Mid January", {"window_stale": True, "date_stale": True}, "Mid-January (last known)"),
        ):
            with self.subTest(expected=expected):
                old = response(dates)["data"]["order"]
                old["delivery"]["currentCommunicatedDeliveryTime"] = period
                new = dict(old, state={"hasCarArrivedAtDealer": True})
                notice, = change_messages("1234", compare(old, new), previous=old, current=new, **stale)
                self.assertIn("Unknown → At dealer", notice)
                report = daily_report("1234", new, [], self.bot.now(), **stale)
                for text in (notice, report):
                    self.assertIn("📅 Estimated delivery · " + expected, text.splitlines())

    def test_current_period_normalized_but_exact_dates_take_priority(self):
        order = response({"initialDateText": "December", "handoverDate": None})["data"]["order"]
        delivery = order["delivery"]
        for period, expected in (("Late in December", "Late December"), ("early in January", "Early January"),
                                 ("mid December", "Mid-December"), ("Mid-Jan. 2038", "Mid-January 2038"),
                                 ("March – April", "March – April")):
            with self.subTest(period=period):
                delivery["currentCommunicatedDeliveryTime"] = period
                self.assertEqual(delivery_dates(order)[0], expected)
        delivery["currentCommunicatedDeliveryTime"] = "Late in December"
        new = dict(order, delivery=dict(delivery, currentCommunicatedDeliveryTime="early in January"))
        alert, = change_messages("1234", compare(order, new), previous=order, current=new)
        self.assertIn("Late December → Early January", alert)
        delivery["estimatedDeliveryDate"] = "2037-12-22"
        self.assertEqual(delivery_dates(order)[0], "2037-12-22")
        order["handoverInformation"] = HANDOVER
        self.assertEqual(delivery_dates(order)[0], "2037-12-21")

    def test_written_dates_preserve_the_precision_of_the_source(self):
        for source, expected in (
            ("Sep. 2038", "September 2038"),
            ("Feb 29th", "February 29"),
            ("March 3rd, 2038", "2038-03-03"),
            ("February 29, 2038", None),
        ):
            with self.subTest(source=source):
                order = response({"initialDateText": source})["data"]["order"]
                self.assertEqual(delivery_dates(order)[0], expected)

    def test_only_month_does_not_invent_a_day_and_booking_is_separate(self):
        order = response({"initialDateText": "December", "handoverDate": None})["data"]["order"]
        order["delivery"]["customerEarliestPossibleHandoverDate"] = "2037-12-19"
        order["acceptedHandover"]["startTime"] = "2037-12-22T16:00:00Z"
        self.assertEqual(delivery_dates(order), ("December", "2037-12-19"))
        report = daily_report("1234", order, [], datetime.now(self.cfg.zone))
        self.assertIn("Estimated delivery · December", report)
        self.assertIn("Confirmed handover · 2037-12-22", report)

    def test_order_event_text_is_not_a_reschedule(self):
        label = {"initialDateText": "March", "handoverDate": None}
        event = {"initialDateText": "POMS: example_event", "handoverDate": None}
        self.assertIsNone(delivery_dates(response(event)["data"]["order"])[0])
        with patch.object(self.bot.client, "fetch", side_effect=[response(label), response(event)]):
            self.bot.check()
            self.assertEqual(self.bot.check(), [])
        self.assertEqual(self.page()["estimate"], "March")

    def test_first_lines_and_priority_messages(self):
        old = response(HANDOVER)["data"]["order"]
        old["dealerInformation"] = {"name": "Example Dealer"}
        self.assertIn("Dealer arrival · Unknown", daily_report("1234", old, [], self.bot.now()))
        old["state"] = {"hasCarArrivedAtDealer": False, "hasInvoice": False}
        new = dict(old, state={"hasCarArrivedAtDealer": True, "hasInvoice": True})
        priority, ordinary = change_messages("1234", compare(old, new), previous=old, current=new)
        self.assertIn("Not at dealer → At dealer · Example Dealer", priority)
        self.assertIn("Estimated delivery · 2037-12-21", priority)
        self.assertNotIn("hasInvoice", priority)
        self.assertIn("hasInvoice", ordinary)
        self.assertNotIn("hasCarArrivedAtDealer", ordinary)
        for title in ("Polestar daily order report", "Order status"):
            lines = daily_report("1234", new, [], self.bot.now(), title).splitlines()
            self.assertEqual(lines[1:3], [
                "📅 Estimated delivery · 2037-12-21", "🚗 Dealer arrival · At dealer · Example Dealer",
            ])
        new["handoverInformation"] = dict(HANDOVER, handoverDate="2037-12-22")
        priority, ordinary = change_messages("1234", compare(old, new), previous=old, current=new)
        self.assertIn("Not at dealer → At dealer", priority)
        self.assertIn("2037-12-21 → 2037-12-22", priority)
        self.assertNotIn("handover date", ordinary)
        self.assertNotIn("handoverInformation.handoverDate", ordinary)

    def test_same_calendar_date_does_not_send_an_alert(self):
        old = response(HANDOVER)["data"]["order"]
        new = dict(old, handoverInformation=dict(HANDOVER, handoverDate="2037-12-21T00:00:00Z"))
        self.assertEqual(change_messages("1234", compare(old, new), previous=old, current=new), [])
