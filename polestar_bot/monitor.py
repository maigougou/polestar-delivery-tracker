"""Order checks, durable notification queue and independent daily reports."""
import hashlib
import logging
import time
import threading
from dataclasses import replace
from datetime import datetime

from .api import OrderClient
from .config import Config
from .diff import compare
from .errors import BotError
from .notify import Telegram
from .report import DAILY_REPORT_TITLE, change_messages, change_value, daily_report, is_order_event
from .responses import save_responses
from .settings import accept_pair, effective
from .storage import Store, files, from_stamp, read, save, stamp

BACKOFF = (60, 300, 900)
FALLBACK = "Could not retrieve the query from Polestar. Using the cached query."


def verify_owner(config, state):
    identity = "\0".join((config.order_id, config.number, config.email.strip().casefold()))
    owner = hashlib.sha256(identity.encode()).hexdigest()
    if state.get("owner", owner) != owner:
        raise BotError("owner", "Use a separate data directory for each account and order.")
    return owner


def secret_filter(config, value):
    """Do not include credentials even if echoed in an unrelated response field."""
    tokens = read(config.data_dir / "tokens.json", {})
    secrets = [config.token, config.password, config.web_password]
    if isinstance(tokens, dict):
        secrets += [tokens.get("access_token"), tokens.get("refresh_token")]

    def clean(item):
        if isinstance(item, dict):
            return {key: clean(v) for key, v in item.items()}
        if isinstance(item, list):
            return [clean(v) for v in item]
        if isinstance(item, str):
            for secret in secrets:
                if isinstance(secret, str) and secret:
                    item = item.replace(secret, "[redacted]")
        return item
    return clean(value)


def enqueue(state, *messages):
    if state.get("waiting_setup"):
        return
    state.setdefault("outbox", []).extend(messages)


def incident(state, error):
    problems = state.setdefault("problems", {})
    if error.code not in problems:
        problems[error.code] = error.message
        enqueue(state, "⚠️ " + error.message)


def recovered(state, *, fallback, handover_error=None):
    problems = state.setdefault("problems", {})
    resolved = [key for key in problems if not ((key == "fallback" and fallback)
                or (key == "handover" and handover_error))]
    if resolved:
        enqueue(state, "✅ Recovered\n" + "\n".join("Previous issue · " + problems.pop(k) for k in resolved))
    if fallback:
        incident(state, BotError("fallback", FALLBACK))
    if handover_error:
        incident(state, BotError("handover", handover_error))


class Monitor:
    def __init__(self, config: Config, *, bind=True):
        self.base = config
        self._settings_lock = threading.Lock()
        self.cancel_retry = threading.Event()
        self.cfg = config
        self.store = Store(config.data_dir)
        if bind:
            with self.store.edit() as state:
                self._bind(state)
        else:
            state = self.store.load()
            verify_owner(config, state)
        self.client = OrderClient(config.email, config.password, config.order_id, config.data_dir,
                                  number=config.number)
        self.telegram = None
        self.sync_settings(state)

    def _bind(self, state):
        state["owner"] = verify_owner(self.base, state)
        if not effective(self.base, state).telegram_ready:
            state["waiting_setup"] = True
        else:
            state.pop("waiting_setup", None)

    def set_credentials(self, email, password):
        """Caller holds the check lock. Existing workers should use the new login."""
        with self._settings_lock:
            self.base = replace(self.base, email=email, password=password)
            self.cfg = replace(self.cfg, email=email, password=password)
            self.client.auth.email = email
            self.client.auth.password = password

    def sync_settings(self, state=None):
        with self._settings_lock:
            cfg = effective(self.base, state if state is not None else self.store.load())
            if self.telegram is None or (cfg.token, cfg.chat) != (self.cfg.token, self.cfg.chat):
                self.telegram = Telegram(cfg.token, cfg.chat)
                self.telegram.on_pair = lambda text, chat: accept_pair(self.store, cfg.token, text, chat)
            self.cfg = cfg
            return cfg, self.telegram

    def now(self):
        return datetime.now(self.cfg.zone)

    def _save_sources(self, state, now, *, backfill=False):
        sources = self.client.sources
        self.client.sources = {}
        if not isinstance(sources, dict) or not sources or not state.get("web_account", {}).get("connected"):
            return
        errors = {}
        for key, error in (("finance", self.client.handover_error), ("delivery", self.client.delivery_error)):
            if isinstance(error, BotError):
                errors[key] = error.message
        try:
            save_responses(self.store, state, now, secret_filter(self.cfg, sources), errors, backfill=backfill)
        except (BotError, OSError, ValueError, RecursionError):
            logging.warning("Could not save API responses. Order monitoring will continue.")

    def backfill_handover(self):
        """Seed REST responses for an existing order without another password login."""
        with self.store.lock("check"):
            state = self.store.load()
            account = state.get("web_account", {})
            if (not account.get("connected") or not account.get("monitoring") or state.get("blocked")
                    or self.store.responses.is_file()):
                return
            verify_owner(self.base, state)
            latest = self.store.latest(state)
            if not latest:
                return
            try:
                token = self.client.auth.access_token(session_only=True)
            except BotError as exc:
                logging.warning("Delivery estimate unavailable (%s). Will retry on the next check.", exc.code)
                return
            original = read(self.store.snaps / (state["latest"] + ".json"))
            order = original["data"]["order"].copy()
            self.client.sources = {"order": original}
            self.client.supplement(token, order)
            dates = order.get("handoverInformation")
            window = (order.get("delivery") or {}).get("currentCommunicatedDeliveryTime")
            with self.store.edit() as current:
                if current.get("latest") == state["latest"]:
                    self._save_sources(current, self.now(), backfill=True)
                    if not self.client.handover_error:
                        current.get("problems", {}).pop("handover", None)
                    current["handover_seed"] = secret_filter(self.cfg, {
                        "snapshot": state["latest"], "dates": dates, "window": window})
            if self.client.handover_error:
                logging.warning("Delivery estimate unavailable (%s).", self.client.handover_error.code)
            else:
                logging.info("Retrieved the delivery estimate. Snapshot and schedule unchanged.")

    def flush(self):
        # Only one process sends. Leave the head in the queue until delivery succeeds.
        with self.store.lock("delivery"):
            while True:
                state = self.store.load()
                cfg, client = self.sync_settings(state)
                if not cfg.telegram_ready or state.get("web_account", {}).get("connected") is False:
                    return True
                pending = state.get("outbox")
                if not pending or state.get("retry_at", 0) > time.time():
                    return not pending
                try:
                    client.send(secret_filter(cfg, pending[0]))
                except BotError as error:
                    with self.store.edit() as current:
                        attempts = current.get("send_failures", 0)
                        delay = BACKOFF[min(attempts, 2)] if error.transient else 900
                        current.update(send_failures=attempts + 1, retry_at=time.time() + delay)
                    if attempts == 0:
                        logging.warning("Queued the Telegram message for another attempt. %s", error.message)
                    return False
                with self.store.edit() as current:
                    current["outbox"].pop(0)
                    if current.pop("send_failures", 0):
                        current.pop("retry_at", None)
                        logging.info("Telegram delivery has resumed.")

    def check(self, *, dry=False, show=False, status=False, recipient=..., retry=True, automatic=False):
        self.store.prune(self.now())
        with self.store.lock("check"):
            state = self.store.load()
            account = state.get("web_account", {})
            if account.get("connected") is False or (automatic and account.get("monitoring") is False):
                return
            if recipient is not ... and state.get("recipient_version") != recipient:
                return
            self.sync_settings(state)
            if state.get("blocked"):
                if not dry:
                    with self.store.edit() as current:
                        if state["blocked"] not in current.get("problems", {}).values():
                            incident(current, BotError("blocked", state["blocked"]))
                        elif status:
                            enqueue(current, state["blocked"])
                raise BotError("blocked", state["blocked"])
            try:
                response = self._fetch(retry=retry and not dry)
                if response is None:  # A management action interrupted the retry delay.
                    return
                return self._success(response, dry, show, status, recipient)
            except BotError as error:
                message = error.message
                if error.block_login:
                    if account:
                        message += " Automatic sign-in paused. Sign in again on the Account page."
                    else:
                        message += (" Automatic sign-in paused. After resolving the issue, run "
                                    "bash unraid.sh resume-login on Unraid or "
                                    "sudo polestar-bot --resume-login on a systemd host.")
                with self.store.edit() as current:
                    if error.block_login:
                        current["blocked"] = message
                        # A mistyped email on the very first attempt must be correctable.
                        if (not current.get("latest") and not (self.cfg.data_dir / "tokens.json").exists()
                                and not files(self.store.previews) and not files(self.store.snaps)):
                            current.pop("owner", None)
                    if not dry:
                        current["last_attempt"] = stamp(self.now())
                        repeat = error.code in current.get("problems", {})
                        incident(current, BotError(error.code, message))
                        if repeat and status:
                            enqueue(current, "Order check failed. " + message)
                raise BotError(error.code, message, block_login=error.block_login) from None

    def _fetch(self, retry):
        for attempt in range(len(BACKOFF) + 1):
            try:
                payload = self.client.fetch()
                number = payload["data"]["order"].get("orderNumber")
                if number is not None and str(number) != self.cfg.number:
                    raise BotError("number", "Order check stopped. The order number does not match.")
                if (number is None and not payload["data"]["order"].get("id")
                        and self.store.load().get("web_account")):
                    raise BotError("number", "Polestar returned no order number or ID to verify.")
                return payload
            except BotError as error:
                if not retry or not error.transient or error.block_login or attempt == len(BACKOFF):
                    raise
                logging.info("Network error. Retrying in %d seconds.", BACKOFF[attempt])
                if self.store.load().get("web_account"):
                    if self.cancel_retry.wait(BACKOFF[attempt]):
                        return None
                else:
                    time.sleep(BACKOFF[attempt])

    def _success(self, response, dry, show, status, recipient, *, web_login=False):
        now = self.now()
        response = secret_filter(self.cfg, response)
        last_state = self.store.load()
        previous = self.store.latest(last_state)
        previous_date_stale = "handover" in last_state.get("problems", {})
        if dry and not previous:
            previews = files(self.store.previews)
            if previews:
                previous = read(previews[-1])
        order = response["data"]["order"]
        before = previous["data"]["order"] if previous else None
        date_error = None
        if isinstance(getattr(self.client, "handover_error", None), BotError):
            date_error = self.client.handover_error.message
            if before and before.get("handoverInformation"):
                order["handoverInformation"] = before["handoverInformation"]
                if any(before["handoverInformation"].values()):
                    date_error += " Showing the last known delivery estimate."
        # The original estimate can be replaced by a backend event string.
        # Preserve the old label in the snapshot and the exact response under API data.
        hint = order.get("handoverInformation")
        if isinstance(hint, dict) and is_order_event(hint.get("initialDateText")):
            prior = (before or {}).get("handoverInformation") or {}
            label = prior.get("initialDateText") if isinstance(prior, dict) else None
            order["handoverInformation"] = dict(hint, initialDateText=None if is_order_event(label) else label)
        window_stale = False
        if before and isinstance(getattr(self.client, "delivery_error", None), BotError):
            prior = (before.get("delivery") or {}).get("currentCommunicatedDeliveryTime")
            if prior and not (order.get("delivery") or {}).get("currentCommunicatedDeliveryTime"):
                order["delivery"] = dict(order.get("delivery") or {}, currentCommunicatedDeliveryTime=prior)
                window_stale = True
        # An upgrade is silent. Recovery after a failed first lookup is a new estimate.
        if (before and not previous_date_stale
                and "handoverInformation" not in before and "handoverInformation" in order):
            before = dict(before, handoverInformation=order["handoverInformation"])
        changes = compare(before, order, self.cfg.ignore)
        changes = [c for c in changes if c["path"] != "handoverInformation.handoverDate"
                   or change_value(c["path"], c["before"]) != change_value(c["path"], c["after"])]
        alerts = change_messages(self.cfg.number, changes, previous=before, current=order,
                                 date_stale=bool(date_error), previous_date_stale=previous_date_stale,
                                 window_stale=window_stale)
        if not previous:
            alerts.append(f"Monitoring Polestar order {self.cfg.number}. Saved the first snapshot.")
        if dry:
            if before is not None:
                observed = {c["path"] for c in compare(before, order, ())}
                filtered = sorted(observed - {c["path"] for c in changes})
                if filtered:
                    print("Ignored changes (field paths only) ·", ", ".join(filtered))
            save(self.store.previews / (stamp(now) + ".json"), response)
        else:
            with self.store.edit() as state:
                if web_login:
                    self._bind(state)
                    state["web_account"] = dict(email=self.base.email, connected=True, monitoring=True)
                    state.pop("blocked", None)
                    state.pop("next_check", None)
                self.store.commit(state, now, response, changes)
                self._save_sources(state, now)
                state["window_stale"] = window_stale
                state["last_attempt"] = stamp(now)
                if not state.get("paused") or not previous:
                    enqueue(state, *alerts)
                recovered(state, fallback=self.client.query_fallback, handover_error=date_error)

        if show or status or dry:
            history = self.store.history(now)
            if dry and changes:
                history.append((now, changes))
            summary = daily_report(self.cfg.number, order, history, now, title="Polestar order status",
                                   date_stale=bool(date_error), window_stale=window_stale)
            if date_error:
                summary += "\n⚠️ " + date_error
            if status:
                with self.store.edit() as state:
                    if recipient is ... or state.get("recipient_version") == recipient:
                        enqueue(state, summary)
            if show or dry:
                if self.client.query_fallback:
                    print(FALLBACK)
                print(secret_filter(self.cfg, summary))
        logging.info("Received data.order. Changes detected · %d", len(changes))
        return changes

    def report(self, *, dry=False, scheduled=False):
        cfg, _ = self.sync_settings()
        if scheduled and (not cfg.daily_enabled or not cfg.telegram_ready):
            return
        now = self.now()
        self.store.prune(now)
        state = self.store.load()
        latest = self.store.latest(state)
        if latest:
            last = from_stamp(state["latest"]).astimezone(self.cfg.zone)
            text = daily_report(self.cfg.number, latest["data"]["order"], self.store.history(now), now,
                                date_stale=bool(state.get("problems", {}).get("handover")),
                                window_stale=state.get("window_stale", False))
            text += f"\n\nData as of {last:%Y-%m-%d %H:%M %Z}"
            if state.get("problems", {}).get("handover"):
                text += "\n⚠️ " + state["problems"]["handover"]
            if (now.timestamp() - last.timestamp() > 75 * 60 or state.get("blocked")
                    or set(state.get("problems", {})) - {"fallback", "handover"}):
                text += "\n⚠️ Showing the last successful check. The current status is unconfirmed."
        else:
            text = (f"{DAILY_REPORT_TITLE} · {now:%Y-%m-%d}\n"
                    f"No snapshot available for order {self.cfg.number}.")
        if dry:
            print(secret_filter(self.cfg, text))
        else:
            with self.store.edit() as state:
                if state.get("web_account", {}).get("connected") is False:
                    return
                current = effective(self.base, state)
                if scheduled and (not current.daily_enabled or current.daily != cfg.daily):
                    return
                enqueue(state, text)
                if scheduled:
                    state["last_report"] = stamp(now)

    def resume_login(self):
        with self.store.lock("check"), self.store.edit() as state:
            state.pop("blocked", None)
            (self.cfg.data_dir / "tokens.json").unlink(missing_ok=True)
        print("Automatic sign-in enabled. The next check will sign in again.")

    def command(self, cmd, *, recipient=...):
        # A new setting may have been saved while getUpdates was in flight.
        def permitted(state):
            return recipient is ... or state.get("recipient_version") == recipient

        if cmd == "/status":
            self.check(status=True, recipient=recipient)
        elif cmd == "/raw":
            with self.store.lock("delivery"):
                state = self.store.load()
                if not permitted(state):
                    return
                cfg, client = self.sync_settings(state)
                latest = self.store.latest(state)
                if not latest:
                    with self.store.edit() as current:
                        enqueue(current, "No snapshot available. Use /status to check the order first.")
                    return
                try:
                    client.document(secret_filter(cfg, latest))
                except BotError:
                    with self.store.edit() as current:
                        enqueue(current, "Could not send the order file. Try /raw again later.")
                    raise
        elif cmd in ("/pause", "/resume"):
            with self.store.edit() as state:
                if not permitted(state):
                    return
                state["paused"] = cmd == "/pause"
                enqueue(state, "Change alerts paused. Order checks and daily report settings are unchanged."
                        if state["paused"] else "Change alerts resumed.")
