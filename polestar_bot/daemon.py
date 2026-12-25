"""Unraid: separate worker threads so order retries never delay the daily report."""
import logging
import random
import threading
import time
from datetime import datetime, timezone

from .errors import BotError
from .storage import from_stamp


def next_check(now, state, jitter):
    """Use elapsed UTC hours even when clocks move forward or repeat an hour."""
    epoch = int(now.timestamp())
    hour = epoch - epoch % 3600
    last = state.get("last_attempt")
    if last and from_stamp(last).timestamp() >= hour:
        hour += 3600
    return max(epoch, hour) + jitter


def report_due(now, state, daily):
    today = now.date()
    last = state.get("last_report")
    if last and from_stamp(last).astimezone(now.tzinfo).date() >= today:
        return False
    if now.strftime("%H:%M") < daily:
        return False
    # Catch up after downtime, but don't invent a missed morning for a new install.
    started = datetime.fromtimestamp(state["started"], now.tzinfo)
    return bool(last) or started.date() < today or started.strftime("%H:%M") <= daily


def daemon(bot, listen, *, host_web=True):
    from .web import serve

    def worker(name, target):
        def guarded():
            try:
                target()
            except Exception as exc:
                logging.error("Background task %s stopped unexpectedly (%s).", name, type(exc).__name__)

        thread = threading.Thread(name=name, target=guarded, daemon=True)
        thread.start()
        return thread

    def perform_check():
        try:
            bot.check(automatic=True)
        except BotError as exc:
            logging.warning("%s", exc.message)
        except Exception as exc:
            logging.error("Order check failed (%s).", type(exc).__name__)
            with bot.store.edit() as state:
                from .monitor import incident
                incident(state, BotError("internal", "Order check failed. Check container logs and storage."))
        bot.flush()

    def schedule(now):
        due = next_check(now, bot.store.load(), random.randint(0, 300))
        with bot.store.edit() as state:
            state["next_check"] = due
        logging.info("Next automatic check at %s", datetime.fromtimestamp(due, bot.cfg.zone).isoformat())
        return due

    with bot.store.edit() as state:
        state.setdefault("started", int(time.time()))
    due = None
    web = worker("web", lambda: serve(bot.base, lan=True, store=bot.store, managed=True)) if host_web else None
    poller = worker("telegram", lambda: listen(bot))
    checking = None
    while (web is None or web.is_alive()) and poller.is_alive():
        now = bot.now()
        state = bot.store.load()
        account = state.get("web_account", {})
        if account.get("connected") is False:
            due = None
            time.sleep(1)
            continue
        cfg, _ = bot.sync_settings(state)
        if cfg.telegram_ready and cfg.daily_enabled and report_due(now, state, cfg.daily):
            bot.report(scheduled=True)
            logging.info("Queued the daily report.")
            worker("report", bot.flush)
        if account and (not account["monitoring"] or state.get("blocked")):
            due = None
            time.sleep(1)
            continue
        if due is None or not state.get("next_check"):
            due = schedule(now)
        if now.timestamp() >= due and (checking is None or not checking.is_alive()):
            checking = worker("check", perform_check)
            due = schedule(datetime.fromtimestamp((int(now.timestamp()) // 3600 + 1) * 3600,
                                                   timezone.utc))
        time.sleep(1)
    raise BotError("worker", "The web or Telegram service stopped. Check the port and configuration.")
