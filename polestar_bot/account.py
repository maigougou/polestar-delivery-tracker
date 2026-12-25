"""Private NAS account management. An explicit, verified login activates the scheduler."""
import logging
import os
import re
import secrets
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from .api import OrderClient
from .errors import BotError
from .monitor import Monitor, secret_filter, verify_owner
from .settings import SettingsError, _fields
from .storage import atomic_write, read, save


def session_config(base, state):
    account = state.get("web_account")
    return replace(base, email=account["email"], password="") if account else base


def saved_credentials(cfg, state):
    path = cfg.data_dir / "account.json"
    if (path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077
            or path.stat().st_nlink != 1 or path.stat().st_uid != os.geteuid()):
        raise BotError("account_file", "The saved Polestar account file is unavailable. Sign in again.")
    account = read(path)
    if (not isinstance(account, dict) or account.get("email") != cfg.email or
            account.get("owner") != verify_owner(cfg, state) or
            not isinstance(account.get("password"), str) or not account["password"]):
        raise BotError("account_file", "The saved account does not match the order. Sign in again.")
    return replace(cfg, password=account["password"])


@contextmanager
def publish_login(temp, root):
    """Roll back the private files if the snapshot or state cannot be committed."""
    changed = []
    try:
        for name in ("account.json", "tokens.json"):
            target = root / name
            backup = temp / ("previous-" + name)
            if target.is_file() or target.is_symlink():
                os.replace(target, backup)
            else:
                backup = None
            changed.append((target, backup))
            os.replace(temp / name, target)
        yield
    except BaseException:
        for target, backup in reversed(changed):
            if backup is None:
                target.unlink(missing_ok=True)
            else:
                os.replace(backup, target)
        raise


def start_workers(bot):
    from .daemon import daemon
    from .main import listen

    def run():
        try:
            bot.backfill_handover()
            daemon(bot, listen, host_web=False)
        except Exception as exc:
            logging.error("Monitoring stopped unexpectedly (%s).", type(exc).__name__)

    thread = threading.Thread(name="scheduler", target=run, daemon=True)
    thread.start()
    return thread


class Account:
    def __init__(self, base, store, settings):
        self.base = base
        self.settings = settings
        self.store = store
        self.lock = threading.Lock()
        self.worker = self.bot = None
        state = store.load()
        cfg = session_config(base, state)
        verify_owner(cfg, state)
        # Neither a prefilled config nor an unverified token file is consent.
        if state.get("web_account", {}).get("connected"):
            try:
                cfg = saved_credentials(cfg, state)
            except (OSError, BotError):
                # Remain accessible for repair without using untrusted credentials.
                with self.store.edit() as current:
                    current["blocked"] = "Could not read the private account file. Sign in again under Account."
            self.bot = Monitor(cfg)
            self._activate()

    def _activate(self):
        with self.settings.lock:
            self.settings.setup = False
            # Finish any in-progress standalone pairing via the command poller.
            if self.settings.session:
                client = self.settings.session.get("client")
                cfg, _ = self.bot.sync_settings()
                if client and cfg.telegram_ready and client._token == cfg.token:
                    self.settings.session.pop("client")
        if self.worker is None:
            self.worker = start_workers(self.bot)

    @contextmanager
    def _exclusive_check(self):
        if self.bot:
            self.bot.cancel_retry.set()
        try:
            with self.store.lock("check"):
                yield
        finally:
            if self.bot:
                self.bot.cancel_retry.clear()

    def _login(self, body):
        _fields(body, "email", "password")
        email, password = body["email"], body["password"]
        if (not isinstance(email, str) or len(email) > 254 or
                not re.fullmatch(r"[^\s@\x00-\x1f]+@[^\s@\x00-\x1f]+", email.strip()) or
                not isinstance(password, str) or not password or len(password) > 1024):
            raise SettingsError("Enter your Polestar ID email address and password.")
        cfg = replace(self.base, email=email.strip(), password=password)
        owner = verify_owner(cfg, self.store.load())
        # Never validate a new password against a previously cached session.
        # The isolated login cannot replace a working session on an API error.
        with tempfile.TemporaryDirectory(dir=self.store.root, prefix=".signin-") as directory:
            temp = Path(directory)
            query = self.store.root / "query.graphql"
            if query.is_file():
                atomic_write(temp / query.name, query.read_text(encoding="utf-8"))
            client = OrderClient(cfg.email, password, cfg.order_id, temp, number=cfg.number)
            result = client.fetch()
            order = result["data"]["order"]
            number = order.get("orderNumber")
            if number is not None and str(number) != cfg.number:
                raise SettingsError("Monitoring did not start. The configured order number does not match.")
            if number is None and not order.get("id"):
                raise SettingsError("Monitoring did not start. Polestar provided no order number or ID to verify.")
            if not read(temp / "tokens.json", {}).get("access_token"):
                raise SettingsError("Could not save your Polestar session. Sign in again.")
            result = secret_filter(replace(cfg, data_dir=temp), result)
            save(temp / "account.json", dict(email=cfg.email, password=password, owner=owner))
            with self._exclusive_check():
                bot = Monitor(cfg, bind=False)
                if (temp / query.name).is_file():
                    os.replace(temp / query.name, query)
                bot.client.query_fallback = client.query_fallback
                bot.client.handover_error = client.handover_error
                bot.client.delivery_error = client.delivery_error
                bot.client.sources = client.sources
                with publish_login(temp, self.store.root):
                    bot._success(result, False, False, False, ..., web_login=True)
                if self.bot:
                    self.bot.set_credentials(cfg.email, password)
                else:
                    self.bot = bot
        self._activate()
        return "Order verified. Monitoring is on."

    def _logout(self):
        with self._exclusive_check(), self.store.lock("delivery"), self.store.edit() as state:
            state["web_account"].update(connected=False, monitoring=False)
            state["recipient_version"] = secrets.token_hex(12)
            for key in ("next_check", "blocked", "outbox", "retry_at", "send_failures", "problems"):
                state.pop(key, None)
            (self.store.root / "tokens.json").unlink(missing_ok=True)
            (self.store.root / "account.json").unlink(missing_ok=True)
            self.store.responses.unlink(missing_ok=True)
            self.bot.set_credentials(self.bot.base.email, "")
        with self.settings.lock:
            self.settings.setup = True
        return ("Signed out of Polestar and deleted the saved password and session tokens. "
                "Order history and notification settings are unchanged.")

    def post(self, action, body):
        if not self.lock.acquire(blocking=False):
            raise SettingsError("Another request is in progress. Try again shortly.", 409)
        try:
            if action == "login":
                return {"message": self._login(body)}
            _fields(body)
            state = self.store.load()
            if not self.bot or not state.get("web_account", {}).get("connected"):
                raise SettingsError("Sign in to your Polestar account first.", 409)
            if action == "logout":
                return {"message": self._logout()}
            if state.get("blocked"):
                raise SettingsError("Your Polestar session expired. Sign in again.", 409)
            if action == "check":
                self.bot.check(retry=False)
                return {"message": "Order updated from Polestar."}
            if action in ("pause", "resume"):
                with self._exclusive_check(), self.store.edit() as state:
                    state["web_account"]["monitoring"] = action == "resume"
                    state.pop("next_check", None)
                message = "Automatic order checks paused." if action == "pause" else "Automatic order checks resumed."
                return {"message": message}
            raise SettingsError("Unknown account action.", 404)
        finally:
            self.lock.release()
