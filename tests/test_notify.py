import html
import json
import traceback
import unittest
from email import policy
from email.parser import BytesParser
from unittest.mock import patch

from polestar_bot.errors import BotError
from polestar_bot.notify import Telegram


class TelegramTests(unittest.TestCase):
    def setUp(self):
        factory = patch("polestar_bot.notify.http.client.HTTPSConnection")
        self.connection = factory.start()
        self.addCleanup(factory.stop)
        self.http = self.connection.return_value
        self.response = self.http.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"ok":true,"result":{}}'
        self.token = "123:test-only"
        self.bot = Telegram(self.token, "42")

    @patch("polestar_bot.notify.time.sleep")
    def test_send_escapes_html_and_splits_without_breaking_entities(self, sleep):
        text = "🔴 Important\n<Invoice> & order\n" + "Car🔴&<>" * 1200
        self.bot.send(text)
        chunks = []
        for request in self.http.request.call_args_list:
            verb, url, body, headers = request.args
            self.assertEqual((verb, url), ("POST", f"/bot{self.token}/sendMessage"))
            self.assertEqual(headers["Content-Type"], "application/json")
            payload = json.loads(body)
            self.assertEqual(payload["parse_mode"], "HTML")
            self.assertEqual(payload["chat_id"], "42")
            chunk = payload["text"]
            self.assertLessEqual(len(chunk.encode("utf-16-le")) // 2, 4096)
            self.assertNotIn("<", chunk)
            self.assertNotIn(">", chunk)
            chunks.append(html.unescape(chunk))
        self.assertGreater(len(chunks), 1)
        self.assertEqual("".join(chunks), text)
        self.assertEqual(sleep.call_count, len(chunks) - 1)

    def test_poll_ignores_others_and_advances_offset(self):
        def update(uid, chat, text):
            return {"update_id": uid, "message": {"chat": {"id": chat}, "text": text}}

        self.response.read.return_value = json.dumps({"ok": True, "result": [
            update(1, 42, "/pause"), update(2, 3, "/raw"), update(3, 42, "/status"),
            update(4, 42, "/pause"), update(5, 42, "/resume"), update(6, 42, "/raw"),
            update(7, 42, "/raw extra"), {"update_id": 8}, update(9, -42, "/resume"),
        ]}).encode()
        self.assertEqual(self.bot.poll(2, timeout=20), (10, ["/status", "/pause", "/resume", "/raw"]))
        self.connection.assert_called_once_with("api.telegram.org", timeout=30)
        _, path, body, _ = self.http.request.call_args.args
        self.assertTrue(path.endswith("/getUpdates"))
        self.assertEqual(json.loads(body), {"offset": 2, "timeout": 20, "allowed_updates": ["message"]})
        self.assertEqual(self.http.request.call_count, 1)

    def test_document_is_json_for_owner_without_secrets(self):
        order = {"data": {"order": {"vin": "TEST-VIN", "password": "private",
                                    "url": "https://example.test/?access_token=private&n=1",
                                    "fields": [{"accessToken": "private", "refresh_token": "private"}]}}}
        self.bot.document(order)
        _, path, body, headers = self.http.request.call_args.args
        self.assertTrue(path.endswith("/sendDocument"))
        parts = BytesParser(policy=policy.default).parsebytes(
            f'Content-Type: {headers["Content-Type"]}\r\n\r\n'.encode() + body)
        chat, document = parts.iter_parts()
        self.assertEqual(chat.get_payload(decode=True), b"42")
        self.assertEqual(document.get_filename(), "order.json")
        self.assertEqual(document.get_content_type(), "application/json")
        content = json.loads(document.get_payload(decode=True))
        self.assertEqual(content["data"]["order"]["vin"], "TEST-VIN")
        self.assertEqual(content["data"]["order"]["password"], "[redacted]")
        self.assertIn("?access_token=[redacted]&n=1", content["data"]["order"]["url"])
        self.assertNotIn(b"private", body)
        self.assertEqual(order["data"]["order"]["password"], "private")

    def test_credentials_in_text_are_not_sent(self):
        self.bot.send(f"test {self.token} https://example.test/?refresh_token=private")
        text = json.loads(self.http.request.call_args.args[2])["text"]
        self.assertNotIn(self.token, text)
        self.assertNotIn("private", text)

    def test_errors_are_safe_and_transient_when_retryable(self):
        for status, transient in [(401, False), (429, True), (503, True), (302, False), (200, False)]:
            with self.subTest(status=status):
                self.response.status = status
                self.response.read.return_value = json.dumps({
                    "ok": False, "error_code": 403, "description": self.token,
                }).encode()
                with self.assertRaises(BotError) as caught:
                    self.bot.send("test")
                self.assertEqual(caught.exception.transient, transient)
                self.assertNotIn(self.token, str(caught.exception))
        self.http.request.side_effect = TimeoutError(f"/bot{self.token}/getUpdates")
        try:
            self.bot.poll(0)
        except BotError as exc:
            self.assertTrue(exc.transient)
            self.assertNotIn(self.token, traceback.format_exc())
        else:
            self.fail("Missing safe network error")
