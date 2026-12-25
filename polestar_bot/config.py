from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .diff import DEFAULT_IGNORE
from .errors import BotError

DEFAULT_FILE = Path("/etc/polestar-bot/config.env")
DEFAULT_DIR = Path("/var/lib/polestar-bot")


def _invalid(reason: str) -> BotError:
    return BotError("config", "Invalid configuration. Check " + reason)


@dataclass(frozen=True)
class Config:
    data_dir: Path
    order_id: str
    number: str
    email: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    token: str = field(default="", repr=False)
    chat: str = field(default="", repr=False)
    zone: ZoneInfo = field(default_factory=lambda: ZoneInfo("America/Toronto"))
    daily: str = "08:00"
    ignore: tuple[str, ...] = DEFAULT_IGNORE
    port: int = 8787
    web_password: str = field(default="", repr=False)
    daily_enabled: bool = True

    @property
    def telegram_ready(self):
        return bool(self.token and re.fullmatch(r"-?[1-9][0-9]*", self.chat))

    def require(self, *, login: bool = False, telegram: bool = False):
        if login and not (self.email and self.password):
            raise _invalid("POLESTAR_EMAIL and POLESTAR_PASSWORD")
        if telegram and not self.telegram_ready:
            raise _invalid("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")

    def calendar(self):
        return f"*-*-* {self.daily}:00 {self.zone.key}"


def load(path: Path, directory: Path) -> Config:
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise _invalid("config.env (requires a regular file with permissions 0600)")
    values = {}
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, raw = line.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch("[A-Z][A-Z0-9_]*", key) or key in values:
            raise _invalid(f"config.env line {n} (invalid or duplicate entry)")
        value = raw.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value

    try:
        order_id = str(UUID(values.get("ORDER_ID", "")))
    except ValueError:
        raise _invalid("ORDER_ID") from None
    number = values.get("ORDER_NUMBER", "")
    if not re.fullmatch("[0-9]+", number):
        raise _invalid("ORDER_NUMBER")
    tz = values.get("TZ", "America/Toronto")
    if not re.fullmatch(r"[a-zA-Z0-9_+/-]+", tz):
        raise _invalid("TZ")
    try:
        zone = ZoneInfo(tz)
    except (ValueError, ZoneInfoNotFoundError):
        raise _invalid("TZ and your system time zone database (tzdata)") from None
    daily = values.get("DAILY_REPORT_TIME", "08:00")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", daily, flags=re.ASCII):
        raise _invalid("DAILY_REPORT_TIME (HH:MM)")
    port = values.get("WEB_PORT", "8787")
    if not (re.fullmatch("[0-9]{1,5}", port) and 1024 <= int(port) <= 65535):
        raise _invalid("WEB_PORT")
    ignore = values.get("IGNORE_FIELDS", ",".join(DEFAULT_IGNORE))
    return Config(directory, order_id, number, values.get("POLESTAR_EMAIL", ""),
                  values.get("POLESTAR_PASSWORD", ""), values.get("TELEGRAM_BOT_TOKEN", ""),
                  values.get("TELEGRAM_CHAT_ID", ""), zone, daily,
                  tuple(s.strip() for s in ignore.split(",") if s.strip()), int(port),
                  values.get("WEB_PASSWORD", ""))
