"""Test container setup in a disposable private volume without network access."""
import base64
import getpass
import hashlib
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from http.client import HTTPSConnection
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from polestar_bot import bootstrap
from polestar_bot.config import load
from polestar_bot.storage import Store
from polestar_bot.web import make_server, tls_context

ORDER = "00000000-0000-4000-8000-000000000001"
NUMBER = "00123456"
PASSWORD = ' test "#=password$ '
LAN = "192.168.10.25"


def openssl_supported():
    if not shutil.which("openssl"):
        return False
    for command, options in (("req", ["-addext"]), ("verify", ["-verify_ip", "-partial_chain", "-trusted"])):
        result = subprocess.run(["openssl", command, "-help"], capture_output=True, text=True)
        if any(option not in result.stdout + result.stderr for option in options):
            return False
    return True


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "config.env"
        self.crt, self.key = self.root / "web.crt", self.root / "web.key"
        self.addCleanup(os.umask, os.umask(0o077))

    def setup_volume(self, address="127.0.0.1", *, answers=(), passwords=(), status=0):
        output = StringIO()
        with patch.object(bootstrap, "DEFAULT_FILE", self.config), patch.dict(os.environ, BIND_IP=address), \
                patch("builtins.input", side_effect=answers) as prompt, \
                patch("getpass.getpass", side_effect=passwords) as masked, \
                redirect_stdout(output), redirect_stderr(output):
            result = bootstrap.main()
            if not answers:
                prompt.assert_not_called()
            if not passwords:
                masked.assert_not_called()
        text = output.getvalue()
        for secret in (ORDER, NUMBER, PASSWORD, "PRIVATE KEY", "Traceback"):
            self.assertNotIn(secret, text)
        self.assertEqual(result, status, text)
        return text

    def test_only_loopback_and_private_lan_addresses_are_allowed(self):
        for address in ("127.0.0.1", "10.0.0.2", "172.16.0.1", "172.31.255.254", LAN):
            self.assertEqual(bootstrap.private_ip(address), address)
        for address in ("", "localhost", "0.0.0.0", "::1", "127.0.0.2", "169.254.1.1",
                        "172.32.0.1", "203.0.113.1", "10.0.0.1:8789", "10.0.0.0/8"):
            with self.subTest(address=address):
                self.setup_volume(address, status=1)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_or_cancelled_setup_leaves_no_files(self):
        valid = (ORDER, NUMBER, "")
        for answers, passwords in [
            (("invalid",), ()), ((ORDER, "12/34"), ()), ((ORDER, NUMBER, "../UTC"), ()),
            (valid, ("short",)), (valid, ("invalid\npassword",)), (valid, (PASSWORD, "different")),
            (valid, getpass.GetPassWarning), (valid, KeyboardInterrupt),
        ]:
            with self.subTest(answers=answers, passwords=passwords):
                self.setup_volume(answers=answers, passwords=passwords, status=1)
                self.assertEqual(list(self.root.iterdir()), [])

    def test_config_is_private_and_preserved_on_repeat_setup(self):
        with patch.object(bootstrap, "certificate"):
            self.setup_volume(answers=(ORDER.upper(), NUMBER, ""), passwords=(PASSWORD, PASSWORD))
            cfg = load(self.config, self.root)
            self.assertEqual((cfg.order_id, cfg.number, cfg.zone.key), (ORDER, NUMBER, "America/Toronto"))
            self.assertEqual(cfg.web_password, PASSWORD)
            self.assertEqual((cfg.email, cfg.password, cfg.token, cfg.chat), ("", "", "", ""))
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
            before = self.config.read_bytes()
            with patch.object(bootstrap, "atomic_write") as write:
                self.setup_volume()
                write.assert_not_called()
            self.assertEqual(self.config.read_bytes(), before)

    def test_insecure_volume_or_configuration_never_reaches_certificate_setup(self):
        with patch.object(bootstrap, "certificate") as certificate:
            self.root.chmod(0o755)
            self.setup_volume(status=1)
            self.root.chmod(0o700)
            target = self.root / "other.env"
            self.config.symlink_to(target)
            self.setup_volume(status=1)
            self.assertFalse(target.exists())
            self.config.unlink()
            self.config.write_text(f"ORDER_ID={ORDER}\nORDER_NUMBER={NUMBER}\nWEB_PASSWORD={PASSWORD}\n")
            self.config.chmod(0o640)
            self.setup_volume(status=1)
            self.config.chmod(0o600)
            self.config.write_text(f"ORDER_ID={ORDER}\nORDER_NUMBER={NUMBER}\n")
            self.setup_volume(status=1)
            certificate.assert_not_called()

    @unittest.skipUnless(openssl_supported(), "requires OpenSSL with SAN and IP verification support")
    def test_fresh_setup_serves_protected_https_without_contacting_polestar(self):
        self.setup_volume(answers=(ORDER, NUMBER, "UTC"), passwords=(PASSWORD, PASSWORD))
        cfg = load(self.config, self.root / "data")
        with patch("polestar_bot.auth.Session.request") as outgoing, \
                make_server(cfg, Store(cfg.data_dir), ("127.0.0.1", 0), managed=True, setup=True) as server:
            server.tls = tls_context(self.root)
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                auth = "Basic " + base64.b64encode(("polestar:" + PASSWORD).encode()).decode()
                client = ssl.create_default_context(cafile=str(self.crt))
                for route, expected, login in [
                    ("/", 401, False), ("/api/order", 401, False), ("/api/responses", 401, False),
                    ("/", 200, True), ("/api/order", 200, True), ("/api/responses", 403, True),
                ]:
                    with closing(HTTPSConnection("127.0.0.1", server.server_port, context=client, timeout=3)) as conn:
                        conn.request("GET", route, headers={"Authorization": auth} if login else {})
                        response = conn.getresponse()
                        self.assertEqual(response.status, expected)
                        body = response.read()
                        self.assertNotIn(PASSWORD.encode(), body)
                        if route == "/api/order" and login:
                            self.assertTrue(json.loads(body)["setup"])
                outgoing.assert_not_called()
            finally:
                server.shutdown()
                thread.join()

    @unittest.skipUnless(openssl_supported(), "requires OpenSSL with SAN and IP verification support")
    def test_real_certificate_validation_preserves_the_existing_volume(self):
        first = self.setup_volume(LAN, answers=(ORDER, NUMBER, "UTC"), passwords=(PASSWORD, PASSWORD))
        self.assertEqual(load(self.config, self.root).zone.key, "UTC")
        for path in (self.crt, self.key):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(self.crt.read_text())).hexdigest().upper()
        fingerprint = ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))
        self.assertIn(fingerprint, first)
        before = {path: path.read_bytes() for path in (self.config, self.crt, self.key)}
        for address in (LAN, "127.0.0.1"):
            self.assertIn(fingerprint, self.setup_volume(address))
        self.setup_volume("192.168.10.26", status=1)
        self.key.chmod(0o640)
        self.setup_volume(LAN, status=1)
        self.key.chmod(0o600)
        self.assertEqual({path: path.read_bytes() for path in before}, before)

        # Neither a missing key nor a key from another volume should trigger replacement.
        self.key.rename(self.root / "saved.key")
        self.setup_volume(LAN, status=1)
        self.assertFalse(self.key.exists())
        other = self.root / "other"
        other.mkdir(mode=0o700)
        with redirect_stdout(StringIO()):
            bootstrap.certificate(other, LAN)
        (other / "web.key").replace(self.key)
        wrong_key = self.key.read_bytes()
        self.setup_volume(LAN, status=1)
        self.assertEqual(self.key.read_bytes(), wrong_key)
        self.assertEqual(self.config.read_bytes(), before[self.config])
        self.assertEqual(self.crt.read_bytes(), before[self.crt])
