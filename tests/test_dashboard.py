import base64
import json
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from polestar_bot.config import Config
from polestar_bot.daemon import next_check, report_due
from polestar_bot.monitor import Monitor
from polestar_bot.notify import Telegram
from polestar_bot.storage import stamp
from polestar_bot.web import make_server, valid_host

TORONTO = ZoneInfo("America/Toronto")


class ScheduleTests(unittest.TestCase):
    def test_daily_dst_and_catchup(self):
        for date in [(2037, 3, 8), (2037, 11, 1)]:
            now = datetime(*date, 8, 0, tzinfo=TORONTO)
            yesterday = now - timedelta(days=1)
            state = dict(started=yesterday.timestamp(), last_report=stamp(yesterday))
            self.assertFalse(report_due(now - timedelta(seconds=1), state, "08:00"))
            self.assertTrue(report_due(now, state, "08:00"))
            self.assertTrue(report_due(now + timedelta(hours=1), state, "08:00"))
            state["last_report"] = stamp(now)
            self.assertFalse(report_due(now + timedelta(hours=1), state, "08:00"))
            state = dict(started=(now + timedelta(hours=1)).timestamp())
            self.assertFalse(report_due(now + timedelta(hours=1), state, "08:00"))

    def test_hourly_fallback_hour_and_jitter(self):
        first = datetime(2037, 11, 1, 1, 0, tzinfo=TORONTO, fold=0)
        second = first.replace(fold=1)
        self.assertEqual(next_check(first, {}, 300), first.timestamp() + 300)
        state = dict(last_attempt=stamp(first))
        self.assertEqual(next_check(first, state, 1), second.timestamp() + 1)
        self.assertEqual(next_check(second, state, 0), second.timestamp())

    def test_chat_id_challenge_only_in_private_chat(self):
        bot = Telegram("test", "")
        with patch("polestar_bot.notify.secrets.token_hex", return_value="abc"), patch("builtins.print"), \
                patch.object(bot, "_post", return_value=[
                    {"update_id": 1, "message": {"text": "wrong", "chat": {"type": "private", "id": 1}}},
                    {"update_id": 2, "message": {"text": "polestar-abc", "chat": {"type": "group", "id": 2}}},
                    {"update_id": 3, "message": {"text": "polestar-abc", "chat": {"type": "private", "id": 3}}},
                ]) as api:
            self.assertEqual(bot.find_chat(), 3)
            self.assertEqual(api.call_args.args[0], "getUpdates")


class WebTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(Path(tmp.name), "test", "12345678", password="do-not-display",
                          token="keep-private", chat="123456", web_password="private-web-password")
        self.bot = Monitor(self.cfg)

    def launch(self, cfg):
        self.server = server = make_server(cfg, self.bot.store if cfg else None, ("127.0.0.1", 0))
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def get(self, path="/api/order", auth=True, method="GET", **headers):
        if auth:
            headers["Authorization"] = "Basic " + base64.b64encode(b"polestar:private-web-password").decode()
        with closing(HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)) as conn:
            conn.request(method, path, headers=headers)
            res = conn.getresponse()
            return res.status, res.headers, res.read()

    def test_no_data_and_manual_report_does_not_skip_daily(self):
        self.launch(self.cfg)
        self.bot.report()
        self.assertNotIn("last_report", self.bot.store.load())
        self.bot.report(scheduled=True)
        self.assertIn("last_report", self.bot.store.load())
        data = json.loads(self.get()[2])
        self.assertEqual(data["flags"], [])
        self.assertIsNone(data["last"])
        self.assertFalse(data["demo"])
        self.assertEqual(data["todos"], [])

    def test_web_exposes_only_curated_data(self):
        self.launch(self.cfg)
        now = self.bot.now()
        with self.bot.store.edit() as state:
            self.bot.store.commit(state, now, {"data": {"order": {
                "state": {"hasCarDelivered": True}, "consumer": {"ssn": "very-private"},
                "paymentInformation": {"accountNumber": "secret-account"},
                "delivery": {"customerEarliestPossibleHandoverDate": "2038-01-05"}
            }}}, [{"path": "consumer.ssn", "before": "very-private", "after": "very-private-2",
                   "important": False, "kind": "changed"}])
        status, headers, body = self.get()
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        for secret in ("very-private", "secret-account", self.cfg.token, self.cfg.password,
                       self.cfg.web_password):
            self.assertNotIn(secret, body.decode())
        data = json.loads(body)
        self.assertEqual(data["earliest"], "2038-01-05")
        self.assertTrue(data["flags"][0]["value"])
        self.assertIsNone(data["changes"][0]["before"])

    def test_dashboard_handover_times_and_task_deadlines(self):
        self.launch(self.cfg)
        due = (self.bot.now().date() + timedelta(days=2)).isoformat()
        order = {
            "acceptedHandover": {"startTime": "2037-12-23T17:00:00Z", "endTime": "2037-12-23T17:30:00Z",
                                 "timeZone": "America/Toronto"},
            "paymentDueDate": due, "payment": {"status": "UNPAID"},
        }
        with self.bot.store.edit() as state:
            self.bot.store.commit(state, self.bot.now(), {"data": {"order": order}}, [])
        data = json.loads(self.get()[2])
        self.assertEqual(data["accepted"], "2037-12-23 12:00 EST to 2037-12-23 12:30 EST (America/Toronto)")
        self.assertEqual(data["limits"]["Payment"], due)
        self.assertEqual(data["todos"], [f"Review the outstanding balance (Payment deadline {due})"])

    def test_private_network_hosts_and_read_only_web(self):
        self.launch(self.cfg)
        for hostname in ("localhost:8787", "192.168.1.25:8787", "tower.local", "tower:8787"):
            self.assertTrue(valid_host(hostname))
        self.assertEqual(self.get(auth=False)[0], 401)
        self.assertEqual(self.get(Host="outside.example.org")[0], 403)
        self.assertEqual(self.get(**{"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.get("/api/order", method="POST")[0], 405)
        for path in ("/../config.env", "/state.json", "/tokens.json", "/raw", "/api/order.json"):
            self.assertEqual(self.get(path)[0], 404)

    def test_demo_does_not_read_private_data(self):
        self.launch(None)
        with patch("polestar_bot.storage.Store.load", side_effect=AssertionError):
            order = json.loads(self.get(auth=False)[2])
            self.assertTrue(order["demo"])
            self.assertEqual(len(order["flags"]), 19)
            for path in ("/", "/style.css", "/app.js", "/car.png"):
                self.assertEqual(self.get(path, auth=False)[0], 200)

    def test_another_order_cannot_read_old_snapshot(self):
        self.launch(replace(self.cfg, number="99"))
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.get()[0], 503)


class DaemonTests(unittest.TestCase):
    def test_daily_is_sent_while_network_check_is_pending(self):
        from polestar_bot.daemon import daemon
        from polestar_bot.errors import BotError
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as directory:
            bot = Monitor(Config(Path(directory), "test", "123", token="fake", chat="999"))
            now = datetime(2037, 12, 15, 8, 0, tzinfo=TORONTO)
            bot.now = lambda: now
            with bot.store.edit() as state:
                state["started"] = now.timestamp() - 300
            release, delivered, checking, done = [threading.Event() for _ in range(4)]

            def fetch():
                checking.set()
                release.wait(3)
                return {"data": {"order": {"orderNumber": 123}}}

            bot.client = Mock(query_fallback=False)
            bot.client.fetch.side_effect = fetch
            bot.telegram = Mock()

            def sent(text):
                if "Polestar daily order report" in text:
                    delivered.set()
                elif "Monitoring Polestar order" in text:
                    done.set()

            bot.telegram.send.side_effect = sent

            def tick(_):
                self.assertTrue(checking.wait(2))
                self.assertTrue(delivered.wait(2))
                release.set()
                self.assertTrue(done.wait(2))
                with bot.store.lock("delivery"):
                    self.assertIn("latest", bot.store.load())
                raise KeyboardInterrupt

            try:
                with patch("polestar_bot.web.serve", lambda *a, **kw: release.wait(5)), \
                        patch("polestar_bot.daemon.random.randint", return_value=0), \
                        patch("polestar_bot.daemon.time.sleep", side_effect=tick), \
                        self.assertRaises(KeyboardInterrupt):
                    daemon(bot, lambda _: release.wait(5))
            finally:
                release.set()
            self.assertEqual(bot.telegram.send.call_count, 2)
            self.assertEqual(bot.store.load()["next_check"], now.timestamp() + 3600)
