"""CLI and Telegram command listener. Scheduling runs in Docker or via systemd."""
import argparse
import logging
import os
import time
from pathlib import Path

from .config import DEFAULT_DIR, DEFAULT_FILE, load
from .errors import BotError
from .monitor import BACKOFF, Monitor, verify_owner
from .settings import effective
from .storage import read
from .notify import Telegram


def listen(bot):
    failures = 0
    while True:
        bot.flush()
        state = bot.store.load()
        if state.get("web_account", {}).get("connected") is False:
            time.sleep(1)
            continue
        cfg, client = bot.sync_settings(state)
        if not cfg.telegram_ready:
            time.sleep(2)
            continue
        recipient = state.get("recipient_version")
        offset = state.get("offset", 0)
        try:
            next_offset, commands = client.poll(offset)
        except BotError as exc:
            if not failures:
                logging.warning("Telegram polling failed. %s", exc.message)
            delay = BACKOFF[min(failures, 2)]
            for _ in range(delay // 5):
                time.sleep(5)
                if bot.store.load().get("recipient_version") != recipient:
                    break
            failures += 1
            continue
        if failures:
            logging.info("Telegram polling resumed.")
            failures = 0
        for cmd in commands:
            if bot.store.load().get("recipient_version") != recipient:
                break
            try:
                bot.command(cmd, recipient=recipient)
            except BotError as exc:
                logging.warning("%s", exc.message)
            bot.flush()
        if next_offset != offset:
            with bot.store.edit() as state:
                if state.get("recipient_version") == recipient:
                    state["offset"] = next_offset


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Polestar delivery tracker")
    parser.add_argument("--config", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--dry-run", action="store_true", help="print the result without sending or queuing Telegram messages")
    parser.add_argument("--lan", action="store_true", help="listen on container network interfaces")
    actions = parser.add_mutually_exclusive_group()
    for key, help_text in {
        "once": "check now and print a summary", "check": "run a scheduled check", "report-now": "send the latest summary",
        "scheduled-report": "run a scheduled digest", "listen": "listen for Telegram commands",
        "test-telegram": "send a Telegram test message", "resume-login": "clear the authentication pause and cached session",
        "chat-id": "pair a private chat to find its ID",
        "setup": "serve the HTTPS dashboard and monitor after sign-in",
        "validate-setup": "check dashboard configuration",
        "daemon": "start the scheduler, Telegram and legacy HTTP dashboard",
        "web": "start the local dashboard", "demo": "start a dashboard with synthetic data",
        "calendar": "print the systemd digest schedule", "validate": "check the configuration",
    }.items():
        actions.add_argument("--" + key, dest="action", action="store_const", const=key, help=help_text)
    args = parser.parse_args(argv)
    if not args.action:
        if not args.dry_run:
            parser.error("choose an action such as --once --dry-run")
        args.action = "once"
    if args.dry_run and args.action not in ("once", "check", "report-now", "scheduled-report", "test-telegram"):
        parser.error("this action does not support --dry-run")
    return args


def run(args):
    action, dry = args.action, args.dry_run
    if action == "demo":
        from .web import serve
        return serve(None, lan=args.lan)
    if action == "setup":
        from .bootstrap import private_ip
        private_ip(os.environ.get("BIND_IP", "127.0.0.1"))
        if not args.config.exists():
            raise BotError("config", "Initialize the dashboard first. See the README for setup commands.")
    cfg = load(args.config, args.data_dir)
    if action in ("daemon", "validate", "web") and not cfg.web_password:
        raise BotError("config", "Set WEB_PASSWORD to protect the dashboard.")
    if action == "calendar":
        print(cfg.calendar())
        return
    if action == "web":
        from .web import serve
        return serve(cfg, lan=args.lan)
    state = read(cfg.data_dir / "state.json", {})
    if state.get("web_account") and action in ("setup", "validate-setup", "report-now", "test-telegram"):
        from .account import session_config
        cfg = session_config(cfg, state)
    verify_owner(cfg, state)
    current = effective(cfg, state)
    if action in ("setup", "validate-setup"):
        if not cfg.web_password:
            raise BotError("config", "Set WEB_PASSWORD before starting the dashboard.")
        if action == "validate-setup":
            from .web import tls_context
            if (args.config.parent / "web.crt").exists():
                tls_context(args.config.parent)
            return
        from .web import serve
        return serve(cfg, lan=True, managed=True, setup=True, tls_dir=args.config.parent)
    if action == "chat-id":
        if not current.token:
            raise BotError("telegram_config", "Set TELEGRAM_BOT_TOKEN first.")
        print("TELEGRAM_CHAT_ID=" + str(Telegram(current.token, "").find_chat()))
        return
    setup_allowed = action in ("check", "listen", "daemon", "validate", "scheduled-report")
    if not dry and setup_allowed and not (current.telegram_ready or current.web_password):
        raise BotError("config", "Set WEB_PASSWORD or configure Telegram in config.env.")
    current.require(login=action in ("once", "check", "listen", "validate", "daemon"),
                    telegram=not dry and action != "resume-login" and not setup_allowed)
    if action == "validate":
        print("Configuration valid. No external services contacted.")
        return
    if action == "test-telegram":
        message = f"✅ Telegram test message for Polestar order {cfg.number}."
        if dry:
            print(message)
        else:
            Telegram(current.token, current.chat).send(message)
            print("Telegram accepted the test message. Check the destination chat.")
        return

    bot = Monitor(cfg)
    if action == "daemon":
        from .daemon import daemon
        return daemon(bot, listen)
    if action == "listen":
        return listen(bot)
    if action == "resume-login":
        return bot.resume_login()
    try:
        if action in ("once", "check"):
            bot.check(dry=dry, show=action == "once")
        else:
            bot.report(dry=dry, scheduled=action == "scheduled-report")
    except BotError:
        if not dry:
            bot.flush()
        raise
    if not dry and not bot.flush():
        raise BotError("queued", "Message queued. The Telegram listener will retry delivery.")


def main(argv=None):
    os.umask(0o077)
    logging.basicConfig(format="%(levelname)s %(message)s", level=logging.INFO)
    try:
        run(parse_args(argv))
    except BotError as exc:
        logging.error("%s", exc.message)
        return 1
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        # Exception messages and URLs from lower layers can contain credentials.
        logging.error("Operation failed (%s). Check local files, permissions and configuration.", type(exc).__name__)
        return 1
    return 0
