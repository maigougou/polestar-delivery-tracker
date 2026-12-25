"""Public HTTP only redirects. Account management runs on private HTTPS."""
import base64
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from unittest.mock import patch

from polestar_bot.config import Config
from polestar_bot.errors import BotError
from polestar_bot.storage import Store
from polestar_bot.web import make_server, redirect_server, serve, tls_context


class ManagementTLSTests(unittest.TestCase):
    def test_live_dashboard_requires_password_before_binding(self):
        with tempfile.TemporaryDirectory() as directory, patch("polestar_bot.web.make_server") as server:
            cfg = Config(Path(directory), "test", "123")
            for options in ({}, {"lan": True, "managed": True}, {"lan": True, "setup": True}):
                with self.subTest(options=options), self.assertRaisesRegex(BotError, "WEB_PASSWORD"):
                    serve(cfg, **options)
            server.assert_not_called()
            serve(None)
            server.assert_called_once_with(None, None, ("127.0.0.1", 8787), managed=False, setup=False)

    def start(self, server):
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_no_authentication_or_content_on_redirect_port(self):
        port = self.start(redirect_server(("127.0.0.1", 0), 8789))
        for path in ["/", "/api/order", "/?return=extra"]:
            with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
                conn.request("GET", path)
                response = conn.getresponse()
                self.assertEqual(response.status, 302)
                self.assertEqual(response.getheader("Location"), "https://127.0.0.1:8789/")
                self.assertIsNone(response.getheader("WWW-Authenticate"))
                self.assertFalse(response.read())
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
            conn.request("GET", "/", headers={"Host": "outside.example.org"})
            self.assertEqual(conn.getresponse().status, 403)

    @unittest.skipUnless(shutil.which("openssl"), "requires OpenSSL")
    def test_private_https_and_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            crt, key = path / "web.crt", path / "web.key"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                            "-days", "1", "-keyout", str(key), "-out", str(crt)],
                           check=True, capture_output=True)
            cfg = Config(path, "test", "123", web_password="test-dashboard")
            server = make_server(cfg, Store(path), ("127.0.0.1", 0), managed=True, setup=True)
            server.tls = tls_context(path)
            port = self.start(server)
            client = ssl.create_default_context(cafile=str(crt))
            auth = "Basic " + base64.b64encode(b"polestar:test-dashboard").decode()
            for method, route, status, headers in [
                ("GET", "/", 401, {}),
                ("GET", "/", 200, {"Authorization": auth, "Sec-Fetch-Site": "cross-site",
                                   "Sec-Fetch-Mode": "navigate"}),
                ("GET", "/account.json", 404, {"Authorization": auth}),
                ("POST", "/api/account/resume", 403, {
                    "Authorization": auth, "Origin": f"http://127.0.0.1:{port}",
                    "X-Polestar-Settings": "1", "Content-Type": "application/json"}),
            ]:
                with closing(HTTPSConnection("127.0.0.1", port, context=client, timeout=3)) as conn:
                    conn.request(method, route, b"{}" if method == "POST" else None, headers)
                    response = conn.getresponse()
                    self.assertEqual(response.status, status)
                    self.assertNotIn(b"test-dashboard", response.read())
