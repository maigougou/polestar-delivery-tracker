"""Authenticated Telegram settings. Commit preferences and queue changes together."""
import hashlib
import re
import secrets
import threading
import time
from dataclasses import replace

from .errors import BotError
from .notify import Telegram


class SettingsError(BotError):
    def __init__(self, text, status=400):
        super().__init__("settings", text)
        self.status = status


def effective(cfg, state):
    # Keep the bind-mounted configuration read-only. Only Telegram preferences
    # can override it. Store.edit atomically replaces a mode-0600 file.
    prefs = state.get("notifications", {})
    return replace(cfg, **{k: prefs[k] for k in ("token", "chat", "daily", "daily_enabled")
                           if k in prefs}) if prefs else cfg


def revision(cfg, state):
    keys = (cfg.token, cfg.chat, cfg.daily, cfg.daily_enabled, state.get("paused", False),
            state.get("settings_version", ""))
    return hashlib.sha256(repr(keys).encode()).hexdigest()


def public_settings(base, state, managed):
    cfg = effective(base, state)
    editable = bool(cfg.web_password)
    return {
        "editable": editable,
        "reason": "" if editable else "Set a unique WEB_PASSWORD in config.env and restart the service.",
        "token_set": bool(cfg.token), "chat": cfg.chat if editable else "",
        "changes": not state.get("paused"), "daily_enabled": cfg.daily_enabled,
        "daily": cfg.daily, "zone": cfg.zone.key, "time_editable": managed,
        "revision": revision(cfg, state) if editable else "",
    }


def _fields(body, *keys):
    if not isinstance(body, dict) or set(body) != set(keys):
        raise SettingsError("Some settings are missing or unrecognized.")


def _credentials(cfg, payload, *, pairing=False):
    token = payload["token"]
    if not isinstance(token, str):
        raise SettingsError("Check the bot token format.")
    token = token.strip()
    if token and not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{20,128}", token):
        raise SettingsError("Invalid bot token. Copy the full token from BotFather.")
    token = token or cfg.token
    if not token:
        raise SettingsError("Enter the bot token first.")
    if pairing:
        return token, ""
    chat = payload["chat"]
    if not isinstance(chat, str) or not re.fullmatch(r"-?[1-9][0-9]{0,18}", chat.strip()):
        raise SettingsError("Enter a numeric chat ID or pair in a private chat.")
    return token, chat.strip()


def accept_pair(store, token, text, chat):
    """Called by the active command poller, including across systemd processes."""
    if not text.startswith("polestar-"):
        return
    with store.edit() as state:
        pairing = state.get("pairing", {})
        if (pairing.get("expires", 0) > time.time()
                and pairing.get("hash") == _pair_hash(token, text)
                and not pairing.get("chat")):
            pairing["chat"] = str(chat)


def _pair_hash(token, code):
    return hashlib.sha256((token + "\0" + code).encode()).hexdigest()


class Settings:
    def __init__(self, cfg, store, managed, setup=False):
        self.base = cfg
        self.store = store
        self.managed = managed
        self.setup = setup
        self.lock = threading.Lock()
        self.session = None
        self.expiry = None

    def _expire(self, session_id):
        with self.lock:
            if self.session and self.session["id"] == session_id:
                self.session = None

    def get(self):
        return public_settings(self.base, self.store.load(), self.managed)

    def _save(self, body):
        _fields(body, "token", "chat", "changes", "daily_enabled", "daily", "revision")
        if type(body["changes"]) is not bool or type(body["daily_enabled"]) is not bool:
            raise SettingsError("Notification switches must be true or false.")
        daily = body["daily"]
        if not isinstance(daily, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", daily):
            raise SettingsError("Enter the daily report time in 24-hour format (HH:MM).")
        # Do not redirect an in-flight delivery to a new chat or transfer a
        # previous recipient's backlog. The lock order matches Monitor.flush.
        with self.store.lock("delivery"), self.store.edit() as state:
            cfg = effective(self.base, state)
            if body["revision"] != revision(cfg, state):
                raise SettingsError("Settings changed elsewhere. Reload before saving.", 409)
            token, chat = _credentials(cfg, body)
            if not self.managed and daily != cfg.daily:
                raise SettingsError("Change the daily report time in the systemd timer on your server.")
            if (token, chat) != (cfg.token, cfg.chat):
                for key in ("offset", "retry_at", "send_failures", "outbox", "pairing"):
                    state.pop(key, None)
                state["recipient_version"] = secrets.token_hex(12)
                if not cfg.telegram_ready and state.get("latest"):
                    state["outbox"] = [f"Monitoring Polestar order {cfg.number} using the latest snapshot."]
                if state.get("problems"):
                    state.setdefault("outbox", []).extend("⚠️ " + issue for issue in state["problems"].values())
            prefs = dict(token=token, chat=chat, daily_enabled=body["daily_enabled"])
            if self.managed:
                prefs["daily"] = daily
            state.update(notifications=prefs, paused=not body["changes"],
                         settings_version=secrets.token_hex(12))
            state.pop("waiting_setup", None)
            return public_settings(self.base, state, self.managed)

    def _pair(self, token, cfg):
        code = "polestar-" + secrets.token_hex(5)
        session_id = secrets.token_hex(16)
        expires = time.time() + 120
        paired_bot = not self.setup and token == cfg.token and cfg.telegram_ready
        with self.store.edit() as state:
            state["pairing"] = {"hash": _pair_hash(token, code), "expires": expires}
        # Keep unsaved credentials only in RAM. A token already being polled
        # uses the listener's getUpdates stream instead of starting a second one.
        self.session = {"id": session_id, "expires": expires, "offset": 0}
        if not paired_bot:
            client = Telegram(token, "")
            client.on_pair = lambda text, chat: accept_pair(self.store, token, text, chat)
            self.session["client"] = client
        if self.expiry:
            self.expiry.cancel()
        self.expiry = threading.Timer(120, self._expire, (session_id,))
        self.expiry.daemon = True
        self.expiry.start()
        return {"id": session_id, "code": code}

    def _check_pair(self, body):
        _fields(body, "id")
        session = self.session
        if not session or session["id"] != body["id"] or session["expires"] <= time.time():
            if session and session["expires"] <= time.time():
                self.session = None
            raise SettingsError("Pairing expired. Generate a new code.", 410)
        if "client" in session:
            session["offset"], _ = session["client"].poll(session["offset"], timeout=0)
        chat = self.store.load().get("pairing", {}).get("chat", "")
        if chat:
            self.session = None
            with self.store.edit() as state:
                state.pop("pairing", None)
        return {"chat": chat}

    def post(self, action, body):
        if not self.base.web_password:
            raise SettingsError("Set a dashboard password first.", 403)
        with self.lock:
            cfg = effective(self.base, self.store.load())
            if action == "":
                result = self._save(body)
                self.session = None
                return result
            if action == "/test":
                _fields(body, "token", "chat")
                token, chat = _credentials(cfg, body)
                Telegram(token, chat).send("✅ Polestar Delivery Tracker test message. Alerts are working.")
                return {"message": "Telegram accepted the test message. Check the destination chat."}
            if action == "/pair":
                _fields(body, "token")
                token, _ = _credentials(cfg, body, pairing=True)
                return self._pair(token, cfg)
            if action == "/pair/check":
                return self._check_pair(body)
            raise SettingsError("Unknown settings action.", 404)
