"""Mock Polestar site listening only on loopback and using synthetic credentials."""

import base64
import gzip
import hashlib
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from polestar_bot.api import OrderClient, build_query
from polestar_bot.auth import Endpoints
from polestar_bot.errors import BotError

ORDER = "00000000-0000-4000-8000-000000000001"
BUNDLE = """
const q = gql\x60query GetOrderModel($request: QueryRequest!) {
  order: getOrderModel(getOrderModelRequest:$request) {
    id state { ...StateFields ... on States { ...Details } }
  }
}
${StateFields}\x60;
const s = gql\x60fragment StateFields on States { ...Details } ${Details}\x60;
const d = gql\x60fragment Details on States { isLocked }\x60;
const u = gql\x60fragment Unused on States { unrelated }\x60;
"""


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, value="", status=200, **headers):
        if isinstance(value, dict):
            value = json.dumps(value)
            headers["Content-Type"] = "application/json"
        self.send_response(status)
        for name, v in headers.items():
            self.send_header(name, v)
        self.end_headers()
        self.wfile.write(value.encode() if isinstance(value, str) else value)

    def do_GET(self):
        host = self.server
        url = urlsplit(self.path)
        host.paths.append(url.path)
        if url.path == "/en-ca/order/":
            self.send('<script src="/order/static/index-xy-Z1.js"></script>')
        elif url.path == "/order/static/index-xy-Z1.js":
            self.send(gzip.compress(host.bundle.encode()), **{"Content-Encoding": "gzip"})
        elif url.path == "/.well-known/openid-configuration":
            self.send({"authorization_endpoint": host.base + "/authorize",
                       "token_endpoint": host.base + "/token"})
        elif url.path == "/authorize":
            host.params = parse_qs(url.query)
            self.send(status=302, Location="/keycloak/login",
                      **{"Set-Cookie": "login=ok; Path=/; HttpOnly"})
        elif url.path == "/keycloak/login":
            action = (host.form_origin + "/submit?session=ok&amp;tab=1").replace("/", r"\/")
            self.send('{"pageId":"login","loginAction": "' + action + '"}')
        elif url.path == "/sp/cb.openid":
            state = host.params["state"][0]
            suffix = {"missing": "", "wrong": "&state=wrong"}.get(host.mode, "&state=" + state)
            self.send(status=302, Location=host.base + "/sign-in-callback?code=one" + suffix)
        elif url.path.startswith("/eu-north-1/order-back/v1/delivery-date/"):
            host.delivery_request = self.command, self.path, self.headers
            response = getattr(host, "delivery_response", {"data": {"currentCommunicatedDeliveryTime": None}})
            if isinstance(response, int):
                self.send({"message": "private-window-data"}, status=response)
            else:
                self.send(response)
        elif url.path == f"/eu-north-1/fm/orders/{ORDER}/financeinformation":
            if hasattr(host, "finance_requests"):
                host.finance_requests.append((self.command, self.path, self.headers))
            response = getattr(host, "finance_response", {
                "handoverInformation": {"initialDateText": None, "handoverDate": None},
            })
            if response is None:
                self.close_connection = True  # Drop the connection before sending a response.
            elif isinstance(response, int):
                self.send({"message": "private-finance-data"}, status=response)
            else:
                self.send(response)
        else:
            self.send(status=404)

    def do_POST(self):
        host = self.server
        host.paths.append(self.path)
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/order":
            host.requests.append((self.headers, json.loads(body)))
            response = host.results.pop(0) if host.results else {"data": {"order": {
                "id": ORDER, "state": {"isLocked": False},
            }}}
            if isinstance(response, int):
                self.send(status=response)
            else:
                self.send(response)
            return
        # The sign-in protocol requires an empty credentialId.
        form = parse_qs(body, keep_blank_values=True)
        if self.path == "/submit?session=ok&tab=1":
            host.forms.append((self.headers, form))
            if host.mode == "invalid":
                self.send('{"pageId":"login","error":"Invalid username or password"}')
            elif host.mode == "otp":
                self.send('{"pageId":"login-otp"}')
            else:
                self.send(status=302, Location="/sp/cb.openid")
        elif self.path == "/token":
            host.tokens.append(form)
            if "refresh_token" in form and host.refresh_error:
                self.send({"error": "invalid_grant"}, status=host.refresh_error)
                return
            count = len(host.tokens)
            self.send({"access_token": f"access-{count}", "expires_in": 3600,
                       "refresh_token": f"refresh-{count}"})
        else:
            self.send(status=404)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / "tokens.json"
        host = self.host = HTTPServer(("127.0.0.1", 0), MockHandler)
        self.addCleanup(host.server_close)
        host.base = host.form_origin = "http://127.0.0.1:%d" % host.server_port
        host.mode = ""
        host.bundle = BUNDLE
        host.forms, host.tokens, host.requests, host.results, host.paths = [], [], [], [], []
        host.refresh_error = None
        thread = threading.Thread(target=host.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(host.shutdown)
        callback = patch("polestar_bot.auth.REDIRECT_URI", host.base + "/sign-in-callback")
        callback.start()
        self.addCleanup(callback.stop)
        urls = Endpoints(host.base, host.base, host.base, host.base + "/order")
        self.client = OrderClient("test@example.invalid", "test+&=café☃", ORDER, self.root,
                                  endpoints=urls)

    def expire(self):
        saved = json.loads(self.cache.read_text())
        saved["expires_at"] = 0
        self.cache.write_text(json.dumps(saved))

    def test_login_query_reuse_refresh_and_rotation(self):
        host = self.host
        result = self.client.fetch()
        self.assertEqual(result["data"]["order"]["id"], ORDER)
        self.assertNotIn("/sign-in-callback", host.paths)
        self.assertEqual(host.params["scope"], ["openid profile email customer:attributes"])
        self.assertEqual(host.params["response_mode"], ["query"])
        self.assertEqual(host.params["response_type"], ["code"])
        self.assertEqual(host.params["code_challenge_method"], ["S256"])
        self.assertEqual(host.params["client_id"], ["l3oopkc_10"])
        headers, form = host.forms[0]
        self.assertIn("login=ok", headers["Cookie"])
        self.assertEqual(headers["Content-Type"], "application/x-www-form-urlencoded")
        self.assertEqual(form, {"username": ["test@example.invalid"], "password": ["test+&=café☃"],
                                "credentialId": [""]})
        token = host.tokens[0]
        self.assertEqual(token["grant_type"], ["authorization_code"])
        self.assertEqual(token["redirect_uri"], host.params["redirect_uri"])
        self.assertEqual(token["code"], ["one"])
        verifier = token["code_verifier"][0]
        digest = hashlib.sha256(verifier.encode()).digest()
        self.assertEqual(host.params["code_challenge"],
                         [base64.urlsafe_b64encode(digest).decode().rstrip("=")])
        headers, payload = host.requests[0]
        self.assertEqual(headers["Authorization"], "Bearer access-1")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Origin"], host.base)
        self.assertEqual(payload["operationName"], "GetOrderModel")
        self.assertEqual(payload["variables"], {"request": {"id": ORDER}})
        self.assertEqual(payload["query"].count("fragment Details"), 1)
        self.assertNotIn("Unused", payload["query"])
        self.assertNotIn("${", payload["query"])
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o600)

        self.client.fetch()
        self.assertEqual(len(host.tokens), 1)
        for n in (1, 2):
            self.expire()
            self.client.fetch()
            self.assertEqual(host.tokens[-1], {"grant_type": ["refresh_token"],
                                               "client_id": ["l3oopkc_10"],
                                               "refresh_token": [f"refresh-{n}"]})
            self.assertEqual(json.loads(self.cache.read_text())["refresh_token"], f"refresh-{n+1}")
        self.assertEqual(len(host.forms), 1)

    def test_refresh_network_error_does_not_trigger_login(self):
        self.client.fetch()
        self.expire()
        self.host.refresh_error = 503
        with self.assertRaises(BotError) as failure:
            self.client.fetch()
        self.assertTrue(failure.exception.transient)
        self.assertEqual(len(self.host.forms), 1)
        self.host.refresh_error = 400
        self.client.fetch()
        self.assertEqual(len(self.host.forms), 2)

    def test_wrong_password_or_second_factor(self):
        for mode, expected in (("invalid", "credentials"), ("otp", "manual_login")):
            self.host.mode = mode
            with self.assertRaises(BotError) as failure:
                self.client.fetch()
            self.assertEqual(failure.exception.code, expected)
            self.assertTrue(failure.exception.block_login)
            self.assertNotIn("test+&=", str(failure.exception))
        self.assertEqual(self.host.tokens, [])

    def test_state_required_and_checked(self):
        for mode in ("missing", "wrong"):
            self.host.mode = mode
            with self.assertRaises(BotError) as failure:
                self.client.fetch()
            self.assertEqual(failure.exception.code, "oauth_state")
        self.assertEqual(self.host.tokens, [])

    def test_reject_form_on_other_origin(self):
        self.host.form_origin = self.host.base + "@127.0.0.1:1"
        with self.assertRaises(BotError) as failure:
            self.client.fetch()
        self.assertEqual(failure.exception.code, "auth_origin")
        self.assertFalse(self.host.forms)

    def test_http_or_graphql_rejection_relogin_exactly_once(self):
        self.client.fetch()
        for rejection in (401, 403, {"errors": [{"extensions": {"code": "UNAUTHENTICATED"}}]},
                          {"errors": [{"extensions": {"code": "FORBIDDEN"}}]}):
            before = len(self.host.forms)
            self.host.results = [rejection]
            self.client.fetch()
            self.assertEqual(len(self.host.forms), before + 1)
            self.assertNotEqual(self.host.requests[-2][0]["Authorization"],
                                self.host.requests[-1][0]["Authorization"])
        self.host.results = [401, 401]
        before = len(self.host.forms)
        with self.assertRaises(BotError) as failure:
            self.client.fetch()
        self.assertEqual(failure.exception.code, "order_unauthorized")
        self.assertEqual(len(self.host.forms), before + 1)

    def test_malformed_partial_and_wrong_orders(self):
        for response, expected in (
            ({"data": {"order": None}}, "missing_order"),
            ({"data": {"order": {"id": "wrong"}}}, "wrong_order"),
            ({"errors": [{"extensions": {"code": "NOT_FOUND"}}]}, "not_found"),
            ({"data": {"order": {"id": ORDER}}, "errors": [{"message": "access-1"}]}, "graphql"),
        ):
            self.host.results = [response]
            with self.assertRaises(BotError) as failure:
                self.client.fetch()
            self.assertEqual(failure.exception.code, expected)
            self.assertNotIn("access-1", str(failure.exception))

    def test_dynamic_query_and_cache(self):
        self.assertIsNone(build_query(BUNDLE.replace("fragment Details", "fragment Other")))
        self.assertIsNone(build_query(BUNDLE.replace("isLocked }", "isLocked ")))
        self.host.bundle = "invalid"
        with self.assertRaisesRegex(BotError, "cached query"):
            self.client.fetch()
        self.assertFalse(self.host.forms)
        self.host.bundle = BUNDLE
        self.client.fetch()
        self.host.bundle = "invalid"
        self.client.fetch()
        self.assertTrue(self.client.query_fallback)
        self.assertEqual(self.host.requests[-1][1], self.host.requests[-2][1])
        self.host.bundle = BUNDLE.replace("isLocked", "hasInvoice")
        self.client.fetch()
        self.assertFalse(self.client.query_fallback)
        self.assertIn("hasInvoice", (self.root / "query.graphql").read_text())


if __name__ == "__main__":
    unittest.main()
