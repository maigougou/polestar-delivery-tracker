"""Private files shared across services. Each process lock protects one operation."""
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .errors import BotError

UTC = timezone.utc
STAMP = "%Y%m%dT%H%M%S%fZ"


def atomic_write(path: Path, data: str):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                     delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def save(path: Path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def read(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (UnicodeError, ValueError):
        raise BotError("storage", "Could not parse the saved data. Check the data directory.") from None


def stamp(now):
    return now.astimezone(UTC).strftime(STAMP)


def from_stamp(name):
    return datetime.strptime(name, STAMP).replace(tzinfo=UTC)


def files(directory):
    return sorted(directory.glob("[0-9]" * 8 + "T" + "[0-9]" * 12 + "Z.json"))


class Store:
    def __init__(self, directory: Path):
        self.root = directory
        self.path = directory / "state.json"
        self.responses = directory / "responses.json"
        self.snaps = directory / "snapshots"
        self.events = directory / "changes"
        self.previews = directory / "previews"
        for folder in [directory, self.snaps, self.events, self.previews]:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if folder.is_symlink() or folder.stat().st_mode & 0o077:
                raise BotError("storage", "Use a private data directory with permissions set to 700.")

    @contextmanager
    def lock(self, name):
        # Only the persistent monitor needs POSIX file locking.
        import fcntl

        with (self.root / (name + ".lock")).open("a", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def load(self):
        return read(self.path, {})

    @contextmanager
    def edit(self):
        with self.lock("state"):
            state = self.load()
            yield state
            save(self.path, state)

    def latest(self, state):
        name = state.get("latest")
        if not name:
            return None
        data = read(self.snaps / (name + ".json"))
        if not data:
            raise BotError("snapshot", "The latest snapshot is missing. Check the data directory.")
        # Supplement an older snapshot in memory without changing its contents
        # or claiming that the entire order was queried again.
        seed = state.get("handover_seed")
        if seed and seed["snapshot"] == name:
            order = data["data"]["order"]
            if seed.get("dates"):
                order["handoverInformation"] = seed["dates"]
            if seed.get("window"):
                order["delivery"] = dict(order.get("delivery") or {},
                                         currentCommunicatedDeliveryTime=seed["window"])
        return data

    def commit(self, state, when, response, changes):
        name = stamp(when)
        save(self.snaps / (name + ".json"), response)
        if changes:
            save(self.events / (name + ".json"), changes)
        state["latest"] = name
        state.pop("handover_seed", None)

    def history(self, now, hours=24):
        start = now.astimezone(UTC) - timedelta(hours=hours)
        return [(from_stamp(p.stem).astimezone(now.tzinfo), read(p, []))
                for p in files(self.events) if stamp(start) <= p.stem <= stamp(now)]

    def prune(self, now):
        cutoff = stamp(now.astimezone(UTC) - timedelta(days=90))
        with self.edit() as state:
            for folder in [self.snaps, self.events, self.previews]:
                for path in files(folder):
                    if path.stem < cutoff:
                        path.unlink(missing_ok=True)
            if state.get("latest", cutoff) < cutoff:
                state.pop("latest", None)
                state.pop("handover_seed", None)
                self.responses.unlink(missing_ok=True)
