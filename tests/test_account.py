"""Dashboard → mock OIDC → mock order → dashboard, entirely on loopback."""
import base64
import json
import logging
import socket
import tempfile
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection
from http.server import HTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from polestar_bot.api import OrderClient
from polestar_bot.auth import Endpoints
from polestar_bot.config import Config
from polestar_bot.errors import BotError
from polestar_bot.storage import Store, files, read, save
from polestar_bot.web import make_server
from tests.test_integration import BUNDLE, ORDER, MockHandler

LOOPBACK = ("127.0.0.1", 0)
EMAIL = "driver@example.invalid"
PASSWORD = "unused-test-password+&=123"
NEW_PASSWORD = "updated-test-pass+&#=456"
WEB_PASSWORD = "unused-dashboard-password"
NUMBER = "98765"
LOGIN = {"email": EMAIL, "password": PASSWORD}


def order(**fields):
    return {"data": {"order": {"id": ORDER, "orderNumber": NUMBER,
                               "state": {"isLocked": False}, **fields}}}


class AccountTests(unittest.TestCase):
    def stub(self, obj):
        result = obj.start()
        self.addCleanup(obj.stop)
        return result

    def background(self, server):
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = Config(self.root, ORDER, NUMBER, web_password=WEB_PASSWORD)
        self.tokens = self.root / "tokens.json"
        self.account = self.root / "account.json"
        self.logs = StringIO()
        sink = logging.StreamHandler(self.logs)
        logger = logging.getLogger()
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.INFO)
        logger.addHandler(sink)
        self.addCleanup(logger.removeHandler, sink)

        # Avoid the machine's proxy configuration and reject non-local connections
        # before the socket module can resolve a remote hostname.
        connect = socket.create_connection

        def local_only(address, *args, **kwargs):
            if address[0] != LOOPBACK[0]:
                raise AssertionError("Unexpected non-loopback network connection")
            return connect(address, *args, **kwargs)

        self.stub(patch("socket.create_connection", local_only))
        self.stub(patch("urllib.request.getproxies", return_value={}))
        self.stub(patch("polestar_bot.notify.Telegram._request",
                        side_effect=AssertionError("No Telegram in account tests")))
        self.workers = self.stub(patch("polestar_bot.account.start_workers",
                                      return_value=Mock(spec=threading.Thread)))

        host = self.host = HTTPServer(LOOPBACK, MockHandler)
        host.base = host.form_origin = f"http://127.0.0.1:{host.server_port}"
        host.mode = ""
        host.bundle = BUNDLE
        host.forms, host.tokens, host.requests, host.results, host.paths = [], [], [], [], []
        host.refresh_error = None
        self.background(host)
        self.stub(patch("polestar_bot.auth.REDIRECT_URI", host.base + "/sign-in-callback"))
        endpoints = Endpoints(host.base, host.base, host.base, host.base + "/order")
        init = OrderClient.__init__

        def local_client(client, *args, **kwargs):
            init(client, *args, **kwargs, endpoints=endpoints)

        # Redirect both the one-time login client and subsequent Monitor checks.
        self.stub(patch.object(OrderClient, "__init__", local_client))
        self.launch()

    def launch(self):
        self.store = Store(self.root)
        self.server = make_server(self.cfg, self.store, LOOPBACK, managed=True, setup=True)
        self.background(self.server)

    def assert_private(self, text):
        for secret in (PASSWORD, NEW_PASSWORD, WEB_PASSWORD):
            self.assertNotIn(secret, text)
        self.assertNotRegex(text, r"(?:access|refresh)-[0-9]+")

    def request(self, action=None, payload=None, *, error=False, headers=None, path="/api/order"):
        port = self.server.server_port
        auth = base64.b64encode(("polestar:" + WEB_PASSWORD).encode()).decode()
        fields = {"Authorization": "Basic " + auth}
        body = None
        if action:
            path = "/api/account/" + action
            body = json.dumps({} if payload is None else payload).encode()
            fields.update({"Content-Type": "application/json", "X-Polestar-Settings": "1",
                           "Origin": f"http://127.0.0.1:{port}"})
        for name, value in (headers or {}).items():
            if value is None:
                fields.pop(name)
            else:
                fields[name] = value
        with closing(HTTPConnection(LOOPBACK[0], port, timeout=5)) as conn:
            conn.request("POST" if action else "GET", path, body, fields)
            response = conn.getresponse()
            text = response.read().decode()
        self.assert_private(text)
        self.assert_private(self.logs.getvalue())
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        result = json.loads(text)
        if error:
            self.assertTrue(400 <= response.status < 600, result)
            self.assertTrue(result.get("error"))
        else:
            self.assertEqual(response.status, 200, result)
            if action:
                self.assertTrue(result.get("message"))
        return result

    def assert_account(self, connected, monitoring):
        page = self.request()
        self.assertIs(page["setup"], not connected)
        if not connected:
            self.assertEqual(page["flags"], [])
            self.assertEqual(page["changes"], [])
            self.assertIsNone(page["last"])
        account = page["account"]
        self.assertIs(account["connected"], connected)
        self.assertIs(account["monitoring"], monitoring)

    def assert_secret_files(self, expected=None):
        if expected is None:
            self.assertFalse(self.account.exists())
            self.assertFalse(self.tokens.exists())
        else:
            self.assertEqual(self.account.stat().st_mode & 0o777, 0o600)
            saved = read(self.account)
            self.assertEqual(saved["email"], EMAIL)
            self.assertEqual(saved["password"], expected)
            self.assertEqual(self.tokens.stat().st_mode & 0o777, 0o600)
        for path in self.root.rglob("*"):
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
                self.assertNotIn(WEB_PASSWORD, raw)
                if path == self.account:
                    self.assertNotIn(NEW_PASSWORD if expected == PASSWORD else PASSWORD, raw)
                    self.assertNotRegex(raw, r"(?:access|refresh)-[0-9]+")
                elif path == self.tokens:
                    self.assertNotIn(PASSWORD, raw)
                    self.assertNotIn(NEW_PASSWORD, raw)
                else:
                    self.assert_private(raw)

    def assert_worker_password(self, password):
        bot = self.workers.call_args.args[0]
        self.assertEqual(bot.cfg.password, password)
        self.assertEqual(bot.client.auth.password, password)

    def login(self, password=PASSWORD):
        self.host.results.append(order())
        self.request("login", dict(LOGIN, password=password))
        self.assert_account(True, True)
        self.assert_secret_files(password)
        self.assert_worker_password(password)

    def expire(self):
        saved = read(self.tokens)
        saved["expires_at"] = 0
        save(self.tokens, saved)

    def test_unconnected_setup_stays_offline(self):
        self.assert_account(False, False)
        self.request("check", error=True)
        self.request("resume", error=True)
        self.assertEqual(self.host.paths, [])
        self.workers.assert_not_called()
        self.assert_secret_files()

    def sources(self):
        response = self.request(path="/api/responses")
        self.assertEqual([row["operation"] for row in response["sources"]],
                         ["GetOrderModel", "financeinformation", "delivery-date"])
        return {row["key"]: row for row in response["sources"]}

    def test_private_sources_are_complete_separate_and_bound_to_current_login(self):
        path = "/api/responses"
        self.assertFalse(self.request()["responses_available"])
        self.request(path=path, error=True)
        graph = order(delivery={"customerEarliestPossibleHandoverDate": ""}, languageCode="en",
                      countryCode="ca", orderContent=[{"codes": ["AA", "BB", []]}])
        graph["extensions"] = {"example": False}
        self.host.results = [graph]
        finance = self.host.finance_response = {
            "id": ORDER, "orderNumber": NUMBER, "monthlyCost": None, "totalCashPrice": 1234.5,
            "capabilities": {"canChangeExtras": False}, "customPrice": {}, "financingType": "Cash",
            "handoverInformation": {"handoverDate": "2037-12-21T23:59:59.9999999+00:00",
                                    "initialDateText": "December"},
            "other": {"futureField": [False, 0, " ", None, [], {}]},
        }
        delivery = self.host.delivery_response = {
            "data": {"currentCommunicatedDeliveryTime": "Late in December", "isDelivered": False},
            "meta": [{"example": None}]}
        self.request("login", LOGIN)
        self.assertEqual(self.host.delivery_request[:2],
                         ("GET", f"/eu-north-1/order-back/v1/delivery-date/{NUMBER}/en_CA"))
        self.assertEqual(self.host.delivery_request[2]["Authorization"], "Bearer access-1")
        total = len(self.host.paths)
        summary = self.request()
        self.assertTrue(summary["responses_available"])
        self.assertEqual(summary["estimate"], "2037-12-21")
        snapshot = self.store.latest(self.store.load())
        self.assertNotIn("totalCashPrice", json.dumps(snapshot))
        self.assertNotIn("totalCashPrice", json.dumps(summary))
        self.assertNotIn("totalCashPrice", self.logs.getvalue())
        self.assertEqual(self.store.responses.stat().st_mode & 0o777, 0o600)
        for headers in ({"Authorization": None}, {"Sec-Fetch-Site": "cross-site"},
                        {"Sec-Fetch-Site": "same-site"}, {"Host": "192.168.1.100"}):
            self.request(path=path, error=True, headers=headers)
        sources = self.sources()
        self.assertEqual(len(self.host.paths), total)
        for key, expected in [("order", graph), ("finance", finance), ("delivery", delivery)]:
            self.assertEqual(sources[key]["data"], expected)
            self.assertTrue(sources[key]["time"])
            self.assertIsNone(sources[key]["error"])
        self.request("logout")
        self.assertFalse(self.store.responses.exists())
        self.request(path=path, error=True)
        self.assertFalse(self.request()["responses_available"])

    def test_failed_supplements_preserve_last_response_without_losing_arrival(self):
        self.host.finance_response = {"handoverInformation": {"handoverDate": "2037-12-21"}}
        self.host.delivery_response = {"currentCommunicatedDeliveryTime": "Late in December"}
        self.login()
        original = self.sources()
        self.host.finance_response, self.host.delivery_response = 403, 503
        self.host.results = [order(state={"hasCarArrivedAtDealer": True})]
        self.request("check")
        sources = self.sources()
        for key in ("finance", "delivery"):
            self.assertEqual(sources[key]["data"], original[key]["data"])
            self.assertEqual(sources[key]["time"], original[key]["time"])
            self.assertIn("HTTP", sources[key]["error"])
            self.assertNotIn("private-", str(sources[key]["error"]))
        self.assertTrue(sources["order"]["data"]["data"]["order"]["state"]["hasCarArrivedAtDealer"])
        self.assertEqual(self.request()["estimate"], "2037-12-21")
        self.assertEqual(len(self.host.forms), 1)
        self.host.finance_response = {"orderNumber": "11111", "handoverInformation": {"handoverDate": "2038-01-01"}}
        self.host.delivery_response = {"currentCommunicatedDeliveryTime": "Late in December"}
        self.host.results = [order()]
        self.request("check")
        again = self.sources()
        self.assertEqual(again["finance"]["data"], original["finance"]["data"])
        self.assertTrue(again["finance"]["error"])
        self.assertIsNone(again["delivery"]["error"])

    def test_credentials_cannot_appear_in_business_responses(self):
        self.host.finance_response = {
            "handoverInformation": {"initialDateText": "December"}, "note": PASSWORD,
            "metadata": [{"access_token": "sample-sensitive", "Authorization": "sample-sensitive",
                          "other": "Bearer sample-sensitive", "cookie": "sample-sensitive",
                          "url": "https://example.invalid/file?X-Amz-Signature=sample-sensitive",
                          "nested": ["access-1", "refresh-1", WEB_PASSWORD]}],
        }
        self.login()
        source = self.sources()["finance"]["data"]
        self.assertNotIn("sample-sensitive", json.dumps(source))
        self.assertNotIn("sample-sensitive", self.store.responses.read_text())
        self.assertIn("https://example.invalid/file", source["metadata"][0]["url"])
        self.assert_secret_files(PASSWORD)

    def test_upgrade_fetches_both_responses_without_changing_graphql(self):
        self.login()
        bot = self.server.account.bot
        self.store.responses.unlink()
        original = order(delivery={"customerEarliestPossibleHandoverDate": ""})
        with self.store.edit() as state:
            self.store.commit(state, bot.now(), original, [])
            state["problems"] = {"handover": "Estimated handover date request failed (HTTP 400)."}
        self.host.finance_response = {"monthlyCost": None, "handoverInformation": {"handoverDate": "2037-12-21"}}
        self.host.delivery_response = {"data": {"currentCommunicatedDeliveryTime": "Late in December"}}
        bot.backfill_handover()
        bot.backfill_handover()
        self.assertEqual(self.request()["estimate"], "2037-12-21")
        self.assertEqual(self.request()["errors"], [])
        self.assertEqual(self.sources()["order"]["data"], original)
        self.assertEqual(self.sources()["finance"]["data"], self.host.finance_response)
        self.assertEqual(self.sources()["delivery"]["data"], self.host.delivery_response)
        self.assertEqual(len(self.host.forms), 1)
        self.assertEqual(len(self.host.requests), 1)
        self.assertEqual(self.host.paths.count(self.host.delivery_request[1]), 2)

    def test_login_requires_web_authentication_same_origin_and_valid_form(self):
        for headers in ({"Authorization": None}, {"Authorization": "Basic invalid"},
                        {"Host": "tower.local:8787", "Origin": "http://tower.local:8787"},
                        {"Origin": "http://outside.example.org"}, {"X-Polestar-Settings": None}):
            with self.subTest(headers=headers):
                self.request("login", LOGIN, headers=headers, error=True)
        for payload in ({"email": EMAIL, "password": ""}, {"password": PASSWORD}, {}):
            self.request("login", payload, error=True)
        self.assertEqual(self.host.paths, [])
        self.assert_account(False, False)
        self.assert_secret_files()

    def test_login_proves_ownership_and_stores_credentials_privately(self):
        self.login()
        self.assertEqual(len(self.host.forms), 1)
        self.assertEqual(self.host.forms[0][1], {"username": [EMAIL], "password": [PASSWORD],
                                                "credentialId": [""]})
        self.assertEqual(self.host.requests[0][1]["variables"], {"request": {"id": ORDER}})
        self.assertEqual(read(self.tokens)["refresh_token"], "refresh-1")
        self.assertEqual(len(files(self.store.snaps)), 1)
        self.workers.assert_called_once()

    def test_form_validation_error_identifies_stage_without_session_data(self):
        self.host.form_origin = "https://untrusted.invalid"
        reply = self.request("login", LOGIN, error=True)
        self.assertIn("Polestar sign-in form", reply["error"])
        self.assertIn("Polestar sign-in form", self.logs.getvalue())
        for text in (reply["error"], self.logs.getvalue()):
            for private in ("untrusted.invalid", "session=", "tab=", EMAIL, PASSWORD):
                self.assertNotIn(private, text)
        self.assertEqual(self.host.forms, [])
        self.assert_secret_files()

    def test_pause_resume_manual_check_and_token_rotation(self):
        self.login()
        self.request("pause")
        self.assert_account(True, False)
        self.workers.call_args.args[0].check(automatic=True)
        self.assertEqual(len(self.host.requests), 1)
        self.request("resume")
        self.assert_account(True, True)
        self.expire()
        self.host.results.append(order(state={"isLocked": True}))
        self.request("check")
        self.assertEqual(read(self.tokens)["refresh_token"], "refresh-2")
        self.assertEqual(len(self.host.forms), 1)
        self.assertEqual(self.host.requests[-1][0]["Authorization"], "Bearer access-2")
        self.assertTrue(self.store.latest(self.store.load())["data"]["order"]["state"]["isLocked"])
        self.assert_secret_files(PASSWORD)

    def test_unauthorized_order_reauthenticates_with_verified_password(self):
        self.login()
        self.host.results.extend([401, order()])
        self.request("check")
        self.assertEqual(len(self.host.forms), 2)
        self.assertEqual(self.host.forms[-1][1]["password"], [PASSWORD])
        self.assertEqual(len(files(self.store.snaps)), 2)
        self.assert_secret_files(PASSWORD)

    def test_changed_password_is_used_after_restart_when_refresh_rejected(self):
        self.login()
        self.login(NEW_PASSWORD)
        self.server.shutdown()
        self.server.server_close()
        self.launch()
        self.assert_worker_password(NEW_PASSWORD)
        self.expire()
        self.host.refresh_error = 400
        self.host.results.append(order())
        self.request("check")
        self.assertEqual(self.host.tokens[-2]["grant_type"], ["refresh_token"])
        self.assertEqual(self.host.tokens[-1]["grant_type"], ["authorization_code"])
        self.assertEqual(self.host.forms[-1][1]["password"], [NEW_PASSWORD])
        self.assert_secret_files(NEW_PASSWORD)

    def test_invalid_saved_password_blocks_until_successful_web_login(self):
        self.login()
        self.expire()
        self.host.refresh_error = 400
        self.host.mode = "invalid"
        self.request("check", error=True)
        self.assertEqual(len(self.host.forms), 2)
        self.assertEqual(self.host.forms[-1][1]["password"], [PASSWORD])
        self.assertEqual(self.host.tokens[-1]["grant_type"], ["refresh_token"])
        self.assertTrue(self.request()["blocked"])
        before = len(self.host.paths)
        self.request("check", error=True)
        self.request("resume", error=True)
        with self.assertRaises(BotError):
            self.workers.call_args.args[0].check(automatic=True)
        self.assertEqual(len(self.host.paths), before)
        self.assertEqual(len(files(self.store.snaps)), 1)
        self.host.mode = ""
        self.login(NEW_PASSWORD)
        self.assertFalse(self.request()["blocked"])

    def test_logout_keeps_history_and_same_owner_can_sign_in_after_restart(self):
        self.login()
        before = files(self.store.snaps)
        self.request("logout")
        self.assert_account(False, False)
        self.assert_worker_password("")
        self.assertEqual(files(self.store.snaps), before)
        self.assert_secret_files()
        self.server.shutdown()
        self.server.server_close()
        self.launch()
        self.assert_account(False, False)
        self.request("login", dict(LOGIN, email="someone-else@example.invalid"), error=True)
        self.assertEqual(len(self.host.forms), 1)
        self.assert_secret_files()
        self.login()
        self.assertEqual(len(self.host.forms), 2)
        self.assertEqual(len(files(self.store.snaps)), 2)

    def test_failed_reauthentication_preserves_last_good_snapshot_and_tokens(self):
        self.login()
        tokens = self.tokens.read_bytes()
        account = self.account.read_bytes()
        snapshots = files(self.store.snaps)
        self.host.results.append(order(orderNumber="11111"))
        self.request("login", dict(LOGIN, password=NEW_PASSWORD), error=True)
        self.assertEqual(len(self.host.forms), 2)
        self.assert_account(True, True)
        self.assertEqual(self.tokens.read_bytes(), tokens)
        self.assertEqual(self.account.read_bytes(), account)
        self.assertEqual(files(self.store.snaps), snapshots)
        self.assert_secret_files(PASSWORD)
        self.assert_worker_password(PASSWORD)

    def test_failed_snapshot_commit_restores_previous_credentials(self):
        self.login()
        tokens = self.tokens.read_bytes()
        self.host.results.append(order())
        with patch.object(Store, "commit", side_effect=OSError("write failed")):
            self.request("login", dict(LOGIN, password=NEW_PASSWORD), error=True)
        self.assertEqual(self.tokens.read_bytes(), tokens)
        self.assert_secret_files(PASSWORD)
        self.assert_worker_password(PASSWORD)

    def test_connected_restart_preserves_pause_without_reauthenticating(self):
        self.login()
        self.request("pause")
        self.server.shutdown()
        self.server.server_close()
        self.launch()
        self.assert_account(True, False)
        self.assert_worker_password(PASSWORD)
        self.assertEqual(len(self.host.forms), 1)
        self.request("resume")
        self.assert_account(True, True)

    def test_restart_rejects_non_private_credentials_and_accepts_repair(self):
        self.login()
        self.server.shutdown()
        self.server.server_close()
        self.account.chmod(0o640)
        self.launch()
        self.assertTrue(self.request()["blocked"])
        self.assert_worker_password("")
        before = len(self.host.paths)
        self.request("check", error=True)
        self.assertEqual(len(self.host.paths), before)
        self.login(NEW_PASSWORD)
        self.assertFalse(self.request()["blocked"])

    def test_invalid_credentials_never_activate_monitoring(self):
        self.host.mode = "invalid"
        self.request("login", LOGIN, error=True)
        self.assertEqual(len(self.host.forms), 1)
        self.assertEqual(self.host.requests, [])
        self.assert_account(False, False)
        self.workers.assert_not_called()
        self.assert_secret_files()

    def test_wrong_number_does_not_publish_tokens_or_snapshot(self):
        self.assert_order_rejected(order(orderNumber="12345"))

    def test_wrong_id_does_not_publish_tokens_or_snapshot(self):
        self.assert_order_rejected(order(id="00000000-0000-4000-8000-000000000002"))

    def test_unverifiable_order_does_not_activate(self):
        self.assert_order_rejected({"data": {"order": {"state": {"isLocked": True}}}})

    def assert_order_rejected(self, payload):
        self.host.results.append(payload)
        self.request("login", LOGIN, error=True)
        self.assertEqual(len(self.host.requests), 1)
        self.assert_account(False, False)
        self.workers.assert_not_called()
        self.assertEqual(files(self.store.snaps), [])
        self.assert_secret_files()
