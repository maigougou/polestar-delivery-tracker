"""Telegram Bot API transport. Callers provide plain text, never HTML."""

import html
import http.client
import json
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import closing

from .diff import SECRET_KEY
from .errors import BotError

_COMMANDS = {"/status", "/raw", "/pause", "/resume"}
_URL_CREDENTIAL = re.compile(
    r"([?&#](?:password|(?:access|refresh|id|bearer|bot)[_-]?token|token)=)[^&#\s]+", re.I,
)


def _messages(text: str) -> Iterator[str]:
    """Split before escaping, preferably at a newline. Count emoji as two units."""
    start = 0
    while start < len(text):
        units = 0
        end = start
        while end < len(text):
            char = text[end]
            units += len(html.escape(char, quote=False)) + (ord(char) > 0xFFFF)
            if units > 4096:
                end = text.rfind("\n", start, end) + 1 or end
                break
            end += 1
        chunk = text[start:end]
        if chunk.strip():
            yield html.escape(chunk, quote=False)
        start = end


def _redact(value):
    if isinstance(value, dict):
        return {k: "[redacted]" if SECRET_KEY.search(k) else _redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    if isinstance(value, str):
        return _URL_CREDENTIAL.sub(r"\1[redacted]", value)
    return value


class Telegram:
    def __init__(self, token: str, chat_id: str):
        self._token = token
        self._chat_id = str(chat_id)
        self.on_pair = None

    def _request(self, method: str, body: bytes, content_type: str, timeout: int = 30):
        if not self._token or (method != "getUpdates" and not re.fullmatch(r"-?[0-9]+", self._chat_id)):
            raise BotError("telegram_config", "Check your Telegram bot token and chat ID.")
        # Each request owns its connection, so long polling cannot block a send.
        # Do not follow redirects or expose URL paths, response text or exceptions.
        try:
            with closing(http.client.HTTPSConnection("api.telegram.org", timeout=timeout)) as conn:
                conn.request("POST", f"/bot{self._token}/{method}", body, {"Content-Type": content_type})
                response = conn.getresponse()
                status = response.status
                if status == 200:
                    result = json.loads(response.read())
                    if isinstance(result, dict) and result.get("ok") is True:
                        return result.get("result")
                    status = result.get("error_code") if isinstance(result, dict) else None
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise BotError("telegram_network", "Could not reach Telegram or read its response.",
                           transient=True) from None
        if type(status) is not int or not 100 <= status <= 599:
            raise BotError("telegram_response", "Invalid Telegram response.", transient=True)
        raise BotError(f"telegram_{status}", f"Telegram request failed (error {status}).",
                       transient=status in (408, 429) or status >= 500)

    def _post(self, method: str, payload: dict, timeout: int = 30):
        return self._request(method, json.dumps(payload).encode(), "application/json", timeout)

    def send(self, text: str) -> None:
        text = _redact(text)
        if self._token:
            text = text.replace(self._token, "[redacted]")
        for index, chunk in enumerate(_messages(text)):
            if index:
                time.sleep(1)  # Space out large reports to the same chat.
            self._post("sendMessage", {
                "chat_id": self._chat_id, "text": chunk, "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
            })

    def document(self, data: dict) -> None:
        raw = json.dumps(_redact(data), ensure_ascii=False, indent=2)
        if self._token:
            raw = raw.replace(self._token, "[redacted]")
        boundary = secrets.token_hex(24)
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n'
            f'{self._chat_id}\r\n--{boundary}\r\n'
            'Content-Disposition: form-data; name="document"; filename="order.json"\r\n'
            f'Content-Type: application/json\r\n\r\n{raw}\r\n--{boundary}--\r\n'
        ).encode()
        self._request("sendDocument", body, f"multipart/form-data; boundary={boundary}")

    def find_chat(self) -> int:
        """First time setup only. Never reply to unconfigured chats."""
        challenge = "polestar-" + secrets.token_hex(5)
        print("Send this code privately to your bot within two minutes.\n" + challenge, flush=True)
        deadline = time.monotonic() + 120
        offset = 0
        while time.monotonic() < deadline:
            updates = self._post("getUpdates", {
                "offset": offset, "timeout": 15, "allowed_updates": ["message"],
            }, 25)
            if not isinstance(updates, list):
                raise BotError("telegram_response", "Invalid list of Telegram updates.")
            for update in updates:
                if not isinstance(update, dict) or type(update.get("update_id")) is not int:
                    continue
                offset = update["update_id"] + 1
                msg = update.get("message") or {}
                chat = msg.get("chat") or {}
                if (msg.get("text") == challenge and chat.get("type") == "private"
                        and type(chat.get("id")) is int and chat["id"] > 0):
                    return chat["id"]
        raise BotError("chat_timeout", "No matching code received in a private chat. Try again.")

    def poll(self, offset: int, timeout: int = 25) -> tuple[int, list[str]]:
        updates = self._post("getUpdates", {
            "offset": offset, "timeout": timeout, "allowed_updates": ["message"],
        }, timeout + 10)
        if not isinstance(updates, list):
            raise BotError("telegram_response", "Invalid list of Telegram updates.", transient=True)
        commands = []
        for update in updates:
            uid = update.get("update_id") if isinstance(update, dict) else None
            if type(uid) is not int or uid < offset:
                continue
            # Advance even for ignored chats, unsupported updates or unknown text.
            offset = uid + 1
            message = update.get("message")
            if not isinstance(message, dict):
                continue
            chat = message.get("chat")
            if not isinstance(chat, dict):
                continue
            text = message.get("text")
            if (self.on_pair and chat.get("type") == "private" and type(chat.get("id")) is int
                    and chat["id"] > 0 and isinstance(text, str) and text.startswith("polestar-")):
                self.on_pair(text, chat["id"])
            if str(chat.get("id")) != self._chat_id:
                continue
            if isinstance(text, str) and text.strip() in _COMMANDS:
                commands.append(text.strip())
        return offset, commands
