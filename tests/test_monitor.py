"""Test scheduling, message queues and file state with all external services mocked."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch

from polestar_bot import main
from polestar_bot.config import load
from polestar_bot.errors import BotError
from polestar_bot.monitor import Monitor
from polestar_bot.storage import Store, files, save, stamp

CONFIG = """ORDER_ID=00000000-0000-4000-8000-000000000001
ORDER_NUMBER=98765
POLESTAR_EMAIL=example@example.invalid
POLESTAR_PASSWORD='test #=password'
TELEGRAM_BOT_TOKEN=bot-token-example
TELEGRAM_CHAT_ID=987654
"""


def response(locked=False, **extra):
    return {"data": {"order": {"orderNumber": 98765, "state": {"isLocked": locked}, **extra}}}


class MonitorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config.env"
        self.path.write_text(CONFIG, encoding="utf-8")
        self.path.chmod(0o600)
        self.directory = Path(temp.name) / "data"
        self.cfg = load(self.path, self.directory)
        self.bot = Monitor(self.cfg)
        self.bot.client = Mock(query_fallback=False)
        self.bot.client.fetch.return_value = response()
        self.bot.telegram = Mock()
        self.state = self.bot.store.load
        self.moment = datetime(2037, 12, 14, 8, tzinfo=self.cfg.zone)
        self.bot.now = lambda: self.moment
        self.output = io.StringIO()
        stdout = redirect_stdout(self.output)
        stdout.__enter__()
        self.addCleanup(stdout.__exit__, None, None, None)

    def pending(self):
        return self.state().get("outbox", [])

    def test_config_permissions_validation_and_owner(self):
        self.cfg.require(login=True, telegram=True)
        self.assertEqual(self.cfg.calendar(), "*-*-* 08:00:00 America/Toronto")
        self.assertEqual(self.cfg.password, "test #=password")
        self.assertNotIn(self.cfg.password, repr(self.cfg))
        self.assertNotIn(self.cfg.token, repr(self.cfg))
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.bot.store.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(BotError):
            Monitor(replace(self.cfg, number="12345"))
        self.path.chmod(0o644)
        with self.assertRaises(BotError):
            load(self.path, self.directory)
        self.path.chmod(0o600)
        for invalid in ("TZ=../Toronto", "DAILY_REPORT_TIME=25:00", "ORDER_NUMBER=12345"):
            self.path.write_text(CONFIG + invalid)
            with self.assertRaises(BotError):
                load(self.path, self.directory)
        self.directory.chmod(0o755)
        with self.assertRaises(BotError):
            Store(self.directory)

    def test_locked_login_survives_restart_and_manual_resume(self):
        fetch = self.bot.client.fetch
        fetch.side_effect = BotError("credentials", "Invalid email or password", block_login=True)
        with self.assertRaisesRegex(BotError, "Invalid email or password"):
            self.bot.check()
        self.assertIn("blocked", self.state())
        restarted = Monitor(self.cfg)
        restarted.client = self.bot.client
        with self.assertRaises(BotError):
            restarted.check()
        fetch.assert_called_once()
        self.assertEqual(len(self.pending()), 1)
        token = self.directory / "tokens.json"
        save(token, {"access_token": "invalid"})
        restarted.resume_login()
        self.assertFalse(token.exists())
        fetch.side_effect = None
        restarted.check()
        self.assertNotIn("blocked", self.state())
        self.assertEqual(sum("Recovered" in item for item in self.pending()), 1)

    def test_dry_login_failure_locks_immediately_and_warns_on_next_live_check(self):
        self.bot.client.fetch.side_effect = BotError(
            "manual_login", "Additional verification required", block_login=True,
        )
        with self.assertRaises(BotError):
            self.bot.check(dry=True)
        self.assertEqual(self.pending(), [])
        for _ in range(2):
            with self.assertRaises(BotError):
                self.bot.check()
        self.bot.client.fetch.assert_called_once()
        self.assertEqual(len(self.pending()), 1)
        self.assertIn("Additional verification required", self.pending()[0])

    @patch("polestar_bot.monitor.time.sleep")
    def test_transient_retries_silent_then_dedupe_and_recover(self, sleep):
        error = BotError("network", "Network error", transient=True)
        fetch = self.bot.client.fetch
        fetch.side_effect = [error, error, error, response()]
        self.bot.check()
        self.assertEqual(sleep.call_args_list, [call(60), call(300), call(900)])
        self.assertEqual(len(self.pending()), 1)
        self.assertIn("Monitoring Polestar order", self.pending()[0])
        fetch.side_effect = error
        for _ in range(2):
            with self.assertRaises(BotError):
                self.bot.check()
        self.assertEqual(fetch.call_count, 12)
        self.assertEqual(self.pending().count("⚠️ Network error"), 1)
        self.assertEqual(len(files(self.bot.store.snaps)), 1)
        fetch.side_effect = None
        self.moment += timedelta(hours=1)
        self.bot.check()
        self.assertIn("Recovered", self.pending()[-1])
        self.assertEqual(len(files(self.bot.store.snaps)), 2)

    def test_query_fallback_deduplicates_while_monitoring(self):
        self.bot.client.query_fallback = True
        self.bot.check()
        self.moment += timedelta(hours=1)
        self.bot.client.fetch.return_value = response(True)
        self.bot.check()
        self.assertEqual(sum("cached query" in text for text in self.pending()), 1)
        self.assertIn("state.isLocked", self.pending()[-1])
        self.bot.client.query_fallback = False
        self.moment += timedelta(hours=1)
        self.bot.check()
        self.assertIn("Recovered", self.pending()[-1])

    def test_wrong_order_does_not_change_snapshot(self):
        self.bot.check()
        last = self.state()["latest"]
        self.moment += timedelta(hours=1)
        self.bot.client.fetch.return_value = response(orderNumber=98766)
        with self.assertRaisesRegex(BotError, "order number"):
            self.bot.check()
        self.assertEqual(self.state()["latest"], last)

    def test_paused_updates_history_and_daily_report_but_suppresses_alerts(self):
        self.bot.check()
        self.bot.command("/pause")
        self.moment += timedelta(hours=1)
        self.bot.client.fetch.return_value = response(True)
        self.bot.check()
        self.assertFalse(any("state.isLocked" in text for text in self.pending()))
        self.assertEqual(len(self.bot.store.history(self.moment)), 1)
        self.bot.report()
        self.assertIn("Polestar daily order report", self.pending()[-1])
        self.assertIn("state.isLocked", self.pending()[-1])
        self.bot.command("/resume")
        self.moment += timedelta(hours=1)
        self.bot.client.fetch.return_value = response(False)
        self.bot.check()
        self.assertIn("state.isLocked", self.pending()[-1])
        self.assertIn("Yes → No", self.pending()[-1])

    def test_daily_without_snapshot_without_change_and_stale(self):
        self.bot.report()
        self.assertIn("No snapshot available", self.pending()[-1])
        self.bot.check()
        self.bot.report()
        self.assertIn("No changes detected", self.pending()[-1])
        self.moment += timedelta(hours=2)
        self.bot.report()
        self.assertIn("last successful check", self.pending()[-1])
        self.moment += timedelta(days=91)
        self.bot.report()
        self.assertIn("No snapshot available", self.pending()[-1])
        self.bot.client.fetch.assert_called_once()

    def test_dry_run_cannot_consume_first_real_baseline_or_notify(self):
        self.bot.check(dry=True, show=True)
        self.bot.report(dry=True)
        self.assertIn("98765", self.output.getvalue())
        self.assertEqual(self.pending(), [])
        self.assertNotIn("latest", self.state())
        self.assertEqual(len(files(self.bot.store.previews)), 1)
        self.assertEqual(files(self.bot.store.snaps), [])
        self.bot.telegram.send.assert_not_called()
        self.bot.check()
        self.assertIn("Monitoring Polestar order", self.pending()[0])

    @patch("polestar_bot.monitor.time.time", return_value=1000)
    def test_queue_retries_oldest_first_across_restarts(self, clock):
        self.bot.check()
        self.bot.report()
        expected = [call(msg) for msg in self.pending()]
        self.bot.telegram.send.side_effect = BotError("network", "Send failed", transient=True)
        with self.assertLogs(level="WARNING"):
            self.assertFalse(self.bot.flush())
        self.assertEqual(self.state()["retry_at"], 1060)
        restarted = Monitor(self.cfg)
        restarted.telegram = Mock()
        self.assertFalse(restarted.flush())
        restarted.telegram.send.assert_not_called()
        clock.return_value = 1061
        self.assertTrue(restarted.flush())
        self.assertEqual(restarted.telegram.send.call_args_list, expected)
        self.assertEqual(self.pending(), [])
        self.assertNotIn("retry_at", self.state())

    def test_status_and_raw_redact_credentials(self):
        secrets = [self.cfg.password, self.cfg.token, "access-example", "refresh-example"]
        save(self.directory / "tokens.json", {"access_token": secrets[2], "refresh_token": secrets[3]})
        self.bot.client.fetch.return_value = response(vin=" / ".join(secrets))
        self.bot.command("/status")
        # Delivery may happen after a token rotation.
        save(self.directory / "tokens.json", {"access_token": "replacement"})
        self.bot.command("/raw")
        self.bot.flush()
        self.bot.telegram.document.assert_called_once()
        sent = str(self.bot.telegram.mock_calls)
        self.assertIn("Order status", sent)
        for secret in secrets:
            self.assertNotIn(secret, sent)

    def test_90_day_retention_and_24_hours_across_dst(self):
        store = self.bot.store
        now = datetime(2037, 11, 1, 8, tzinfo=self.cfg.zone)
        utc = now.astimezone(timezone.utc)
        for hours in (24 * 90 + 1, 24 * 90, 25, 24, 1):
            at = utc - timedelta(hours=hours)
            with store.edit() as state:
                store.commit(state, at, response(), [{"age": hours}])
            save(store.previews / (stamp(at) + ".json"), response())
        store.prune(now)
        for folder in (store.snaps, store.events, store.previews):
            self.assertEqual(len(files(folder)), 4)
        self.assertEqual([events[0]["age"] for _, events in store.history(now)], [24, 1])
        store.prune(utc + timedelta(days=91))
        self.assertIsNone(store.latest(store.load()))

    @patch("polestar_bot.main.Telegram")
    @patch("polestar_bot.main.Monitor")
    def test_cli_routes_and_no_telegram_during_preview(self, monitor, telegram):
        base = ["--config", str(self.path), "--data-dir", str(self.directory)]
        main.run(main.parse_args(base + ["--once", "--dry-run"]))
        monitor.return_value.check.assert_called_once_with(dry=True, show=True)
        main.run(main.parse_args(base + ["--report-now", "--dry-run"]))
        monitor.return_value.report.assert_called_once_with(dry=True, scheduled=False)
        monitor.return_value.flush.assert_not_called()
        main.run(main.parse_args(base + ["--test-telegram", "--dry-run"]))
        telegram.assert_not_called()
        main.run(main.parse_args(base + ["--test-telegram"]))
        telegram.return_value.send.assert_called_once()
        self.assertIn("test message", telegram.return_value.send.call_args.args[0])

    @patch("polestar_bot.main.time.sleep")
    def test_listener_persists_offset_and_backs_off(self, sleep):
        self.bot.telegram.poll.side_effect = [
            BotError("poll", "Network error", transient=True), (120, ["/pause"]), KeyboardInterrupt,
        ]
        with self.assertLogs(level="WARNING"), self.assertRaises(KeyboardInterrupt):
            main.listen(self.bot)
        self.assertEqual(sleep.call_args_list, [call(5)] * 12)
        self.assertTrue(self.state()["paused"])
        self.assertEqual(self.state()["offset"], 120)
        self.bot.telegram.poll.assert_called_with(120)


if __name__ == "__main__":
    unittest.main()
