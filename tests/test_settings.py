"""Exercise the settings API on loopback. Never open a Telegram connection."""
import base64
import json
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from polestar_bot.config import Config
from polestar_bot.errors import BotError
from polestar_bot.main import listen
from polestar_bot.monitor import Monitor
from polestar_bot.notify import Telegram
from polestar_bot.settings import accept_pair
from polestar_bot.web import make_server

TOKEN = "123456789:" + "A" * 35
OTHER = "987654321:" + "B" * 35
CHAT = "1234567"
API = "/api/settings"


class SettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(Path(tmp.name), "test", "98765", password="private-polestar-password",
                          web_password="private-settings-password")
        network = patch("polestar_bot.notify.http.client.HTTPSConnection",
                        side_effect=AssertionError("outbound Telegram request"))
        network.start()
        self.addCleanup(network.stop)

    def launch(self, *, managed=True, setup=False, **values):
        cfg = replace(self.cfg, **values)
        self.bot = Monitor(cfg)
        server = make_server(cfg, self.bot.store, ("127.0.0.1", 0), managed=managed, setup=setup)
        self.port = server.server_port
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def request(self, path=API, body=None, *, status=200, headers=None):
        auth = base64.b64encode(("polestar:" + self.cfg.web_password).encode()).decode()
        fields = {"Authorization": "Basic " + auth}
        if body is not None:
            fields.update({"Origin": f"http://127.0.0.1:{self.port}", "X-Polestar-Settings": "1",
                           "Content-Type": "application/json"})
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
        for key, value in (headers or {}).items():
            if value is None:
                fields.pop(key)
            else:
                fields[key] = value
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=3)) as conn:
            conn.request("GET" if body is None else "POST", path, body, fields)
            res = conn.getresponse()
            raw = res.read().decode()
        for secret in (TOKEN, OTHER, self.cfg.password, self.cfg.web_password):
            self.assertNotIn(secret, raw)
        if status == "invalid":
            self.assertTrue(400 <= res.status < 500, (res.status, raw))
        else:
            self.assertEqual(res.status, status, raw)
        if res.status == 200:
            self.assertEqual(res.getheader("Cache-Control"), "no-store")
            return json.loads(raw)
        if res.getheader("Content-Type", "").startswith("application/json"):
            self.assertTrue(json.loads(raw).get("error"))

    @staticmethod
    def form(revision, **values):
        return dict(token=TOKEN, chat=CHAT, changes=True, daily_enabled=True,
                    daily="08:00", revision=revision) | values

    def test_access_requires_password_and_same_origin(self):
        self.launch()
        initial = self.request()
        self.assertTrue(initial["editable"])
        self.assertFalse(initial["token_set"])
        self.request(status=401, headers={"Authorization": None})
        post = self.form(initial["revision"])
        self.request(body=post, status=401, headers={"Authorization": "Basic invalid"})
        for headers in ({"Origin": "http://outside.example.org"}, {"Origin": "null"}, {"Origin": None},
                        {"X-Polestar-Settings": None}, {"Sec-Fetch-Site": "cross-site"},
                        {"Content-Type": "text/plain"}):
            with self.subTest(headers=headers):
                self.request(body=post, headers=headers, status="invalid")
        self.assertEqual(self.request(), initial)

    def test_without_password_network_clients_cannot_write_or_send(self):
        self.launch(web_password="", token=TOKEN, chat=CHAT)
        result = self.request(headers={"Authorization": None})
        self.assertFalse(result["editable"])
        self.assertTrue(result["reason"])
        with patch.object(Telegram, "send") as send, patch.object(Telegram, "_post") as api:
            for suffix in ("", "/test", "/pair", "/pair/check"):
                self.request(API + suffix, self.form(result["revision"]),
                             headers={"Authorization": None}, status="invalid")
            send.assert_not_called()
            api.assert_not_called()

    def test_save_persists_and_dashboard_reflects_both_switches(self):
        self.launch()
        initial = self.request()
        self.assertTrue(initial["time_editable"])
        self.assertEqual(initial["zone"], "America/Toronto")
        self.assertEqual(initial["daily"], "08:00")
        form = self.form(initial["revision"], daily="07:45", daily_enabled=False, changes=False)
        saved = self.request(body=form)
        self.assertNotIn("token", saved)
        self.assertTrue(saved["token_set"])
        self.assertEqual(saved["chat"], CHAT)
        self.assertNotEqual(saved["revision"], initial["revision"])
        self.assertEqual(saved, self.request())
        self.assertEqual(self.bot.store.path.stat().st_mode & 0o777, 0o600)
        # A fresh HTTP server and Monitor must see the same saved configuration.
        self.launch()
        settings = self.request()
        self.assertEqual(settings["daily"], "07:45")
        self.assertFalse(settings["changes"])
        self.assertFalse(settings["daily_enabled"])
        self.assertEqual(settings["chat"], CHAT)
        self.assertTrue(settings["token_set"])
        order = self.request("/api/order")
        self.assertEqual(order["daily"], "07:45")
        self.assertTrue(order["paused"])
        self.assertFalse(order["daily_enabled"])
        self.assertTrue(order["telegram_ready"])
        self.request(body=self.form(settings["revision"], token="", changes=True, daily_enabled=False))
        order = self.request("/api/order")
        self.assertFalse(order["paused"])
        self.assertFalse(order["daily_enabled"])
        self.assertTrue(order["telegram_ready"])

    def test_stale_revision_and_bad_values_leave_settings_untouched(self):
        self.launch(token=TOKEN, chat=CHAT)
        first = self.request()
        current = self.request(body=self.form(first["revision"], token="", daily="09:20"))
        self.request(body=self.form(first["revision"], token=OTHER), status=409)
        for values in ({"daily": "25:10"}, {"daily": "08:60"}, {"chat": "not-a-number"},
                       {"token": "bad-token"}, {"changes": "false"}, {"daily_enabled": 1}):
            with self.subTest(field=next(iter(values))):
                self.request(body=self.form(current["revision"], **values), status="invalid")
        self.request(body=b"{", status="invalid")
        self.request(body=self.form(current["revision"], extra="field"), status="invalid")
        self.request(body=b" " * 4097, status=413)
        self.assertEqual(self.request(), current)

    def test_temporary_test_delivery_does_not_change_settings(self):
        self.launch(token=TOKEN, chat=CHAT)
        initial = self.request()
        with patch.object(Telegram, "send", autospec=True) as send:
            for token, chat in (("", CHAT), (OTHER, "88888")):
                result = self.request(API + "/test", {"token": token, "chat": chat})
                self.assertTrue(result["message"])
                target, text = send.call_args.args
                self.assertEqual(target._token, token or TOKEN)
                self.assertEqual(target._chat_id, chat)
                self.assertIn("test message", text)
                self.assertNotIn(token or TOKEN, text)
            self.assertEqual(send.call_count, 2)
            send.side_effect = BotError("telegram_403", "Telegram request failed (error 403).")
            self.request(API + "/test", {"token": "", "chat": CHAT}, status=502)
        self.assertEqual(initial, self.request())

    def test_pair_only_new_bot_private_chat_with_exact_challenge(self):
        self.launch()
        initial = self.request()

        def update(uid, text, kind="private", chat=777):
            return {"update_id": uid, "message": {"text": text, "chat": {"type": kind, "id": chat}}}

        with patch.object(Telegram, "_post", return_value=[]) as api:
            pair = self.request(API + "/pair", {"token": TOKEN})
            key, code = {"id": pair["id"]}, pair["code"]
            self.assertTrue(code)
            self.assertTrue(key["id"])
            api.return_value = [update(1, "wrong"), update(2, code, "group", -22)]
            self.assertEqual(self.request(API + "/pair/check", key)["chat"], "")
            api.return_value = [update(3, code, chat=int(CHAT))]
            self.assertEqual(self.request(API + "/pair/check", key)["chat"], CHAT)
            self.assertEqual(api.call_args.args[0], "getUpdates")
        self.assertEqual(self.request(), initial)

    def test_active_pair_uses_existing_listener_and_consumes_code_once(self):
        self.launch(token=TOKEN, chat=CHAT)
        with patch.object(Telegram, "_post", return_value=[]) as api:
            pair = self.request(API + "/pair", {"token": ""})
            key = {"id": pair["id"]}
            accept_pair(self.bot.store, OTHER, pair["code"], 111)
            self.assertEqual(self.request(API + "/pair/check", key)["chat"], "")
            api.assert_not_called()
            api.return_value = [{"update_id": 10, "message": {
                "chat": {"type": "private", "id": 222}, "text": pair["code"]}}]
            self.assertEqual(self.bot.telegram.poll(0), (11, []))
            self.assertEqual(self.request(API + "/pair/check", key)["chat"], "222")
            self.request(API + "/pair/check", key, status=410)
            self.assertEqual(api.call_count, 1)
            self.assertEqual(api.call_args.args[0], "getUpdates")
        self.assertEqual(self.request()["chat"], CHAT)

    def test_recipient_change_never_redirects_backlog(self):
        self.launch(token=TOKEN, chat=CHAT)
        with self.bot.store.edit() as state:
            state.update(outbox=["old private report"], retry_at=12345, offset=99)
        payload = self.form(self.request()["revision"], token=OTHER, chat="555")
        self.request(body=payload)
        state = self.bot.store.load()
        self.assertNotIn("old private report", state.get("outbox", []))
        self.assertNotIn("retry_at", state)
        self.assertNotIn("offset", state)
        with self.bot.store.edit() as state:
            state.setdefault("outbox", []).append("new private report")
        with patch.object(Telegram, "send", autospec=True) as send:
            self.assertTrue(self.bot.flush())
            self.assertEqual(send.call_count, 1)
            target, text = send.call_args.args
            self.assertEqual((target._token, target._chat_id), (OTHER, "555"))
            self.assertEqual(text, "new private report")

    def test_disabling_daily_skips_schedule_but_allows_manual_report(self):
        self.launch(token=TOKEN, chat=CHAT)
        payload = self.form(self.request()["revision"], token="", daily_enabled=False)
        self.request(body=payload)
        self.bot.report(scheduled=True)
        state = self.bot.store.load()
        self.assertFalse(state.get("outbox"))
        self.assertNotIn("last_report", state)
        self.bot.report()
        self.assertIn("Polestar daily order report", self.bot.store.load()["outbox"][0])

    def test_changing_recipient_discards_inflight_commands_and_offset(self):
        self.launch(token=TOKEN, chat=CHAT)
        payload = self.form(self.request()["revision"], token=OTHER, chat="555")
        with self.bot.store.edit() as state:
            state["offset"] = 12
        attempts = []

        def poll(target, offset):
            attempts.append((target._chat_id, offset))
            if len(attempts) == 1:
                self.request(body=payload)
                return 13, ["/raw"]
            raise KeyboardInterrupt

        with patch.object(Telegram, "poll", autospec=True, side_effect=poll), \
                patch.object(self.bot, "command") as command, self.assertRaises(KeyboardInterrupt):
            listen(self.bot)
        self.assertEqual(attempts, [(CHAT, 12), ("555", 0)])
        command.assert_not_called()

    def test_telegram_pause_and_resume_are_reflected_in_settings(self):
        self.launch(token=TOKEN, chat=CHAT)
        self.bot.command("/pause")
        self.assertFalse(self.request()["changes"])
        self.bot.command("/resume")
        self.assertTrue(self.request()["changes"])

    def test_systemd_time_stays_owned_by_timer(self):
        self.launch(managed=False, token=TOKEN, chat=CHAT)
        initial = self.request()
        self.assertFalse(initial["time_editable"])
        self.request(body=self.form(initial["revision"], daily="09:45"), status="invalid")
        self.assertEqual(self.request()["daily"], "08:00")

    def test_first_setup_with_only_web_password_and_durable_cli_preferences(self):
        from polestar_bot.main import parse_args, run
        from contextlib import redirect_stdout
        from io import StringIO
        self.launch()
        cfg = self.cfg.data_dir / "config.env"
        cfg.write_text("POLESTAR_EMAIL=sample@example.invalid\nPOLESTAR_PASSWORD=local-only\n"
                       "ORDER_ID=00000000-0000-4000-8000-000000000001\nORDER_NUMBER=98765\n"
                       "WEB_PASSWORD=local-web-test\n", encoding="utf-8")
        cfg.chmod(0o600)
        args = ["--config", str(cfg), "--data-dir", str(self.cfg.data_dir / "runtime")]
        with redirect_stdout(StringIO()):
            run(parse_args(args + ["--validate"]))
        self.assertFalse(self.request("/api/order")["telegram_ready"])
        with patch.object(self.bot.client, "fetch", return_value={"data":{"order":{"orderNumber":98765}}}):
            self.bot.check()
        self.bot.report(scheduled=True)
        self.assertNotIn("last_report", self.bot.store.load())
        self.assertFalse(self.bot.store.load().get("outbox"))
        self.request(body=self.form(self.request()["revision"]))
        self.assertIn("Monitoring Polestar order", self.bot.store.load()["outbox"][0])
        self.assertEqual(self.bot.store.path.stat().st_mode & 0o777, 0o600)
        with patch("polestar_bot.main.load", return_value=self.cfg), \
                patch.object(Telegram, "send", autospec=True) as send, redirect_stdout(StringIO()):
            run(parse_args(["--test-telegram"]))
        self.assertEqual(send.call_args.args[0]._chat_id, CHAT)
        self.assertEqual(send.call_args.args[0]._token, TOKEN)

    def test_setup_requires_password_and_does_not_start_background_services(self):
        from polestar_bot.main import parse_args, run
        with patch("polestar_bot.main.load", return_value=self.cfg) as load, \
                patch("polestar_bot.main.Monitor") as monitor, \
                patch("polestar_bot.web.serve") as serve:
            cfg = self.cfg.data_dir / "config.env"
            options = ["--config", str(cfg)]
            with self.assertRaisesRegex(BotError, "Initialize the dashboard"):
                run(parse_args(options + ["--setup"]))
            load.assert_not_called()
            cfg.touch(mode=0o600)
            run(parse_args(options + ["--validate-setup"]))
            serve.assert_not_called()
            run(parse_args(options + ["--setup"]))
            serve.assert_called_once_with(self.cfg, lan=True, managed=True, setup=True, tls_dir=cfg.parent)
            load.return_value = replace(self.cfg, web_password="")
            with self.assertRaisesRegex(BotError, "WEB_PASSWORD"):
                run(parse_args(options + ["--setup"]))
            monitor.assert_not_called()

    def test_setup_uses_active_credentials_only_for_explicit_pairing(self):
        self.launch(setup=True, token=TOKEN, chat=CHAT)
        with patch.object(Telegram, "_post", return_value=[]) as api:
            self.assertTrue(self.request("/api/order")["setup"])
            self.assertTrue(self.request()["time_editable"])
            api.assert_not_called()
            pair = self.request(API + "/pair", {"token": ""})
            api.return_value = [{"update_id": 1, "message": {"text": pair["code"],
                                "chat": {"type": "private", "id": 444}}}]
            self.assertEqual(self.request(API + "/pair/check", {"id": pair["id"]})["chat"], "444")
            self.assertEqual(api.call_count, 1)
