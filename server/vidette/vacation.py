"""Vacation mode (ADR-0035): keep everything until it is switched off.

    the bot's /vacation, `vidette archive vacation on` ─▶ vacation-mode.json {since, by}
    the archive (vidette.archive): a copy every `vacation_every`, any time of day; nothing
        deleted on this machine (no `keep_local`) or on the target (no `keep_days`, no
        `max_size`); only the target's `min_free` and the collectors' disk caps still hold
    /status: "🏖 on vacation since …"

A plain file next to serve's database, like incident mode (vidette.incident.mode): the
archive runs inside serve and from the command line, and a file needs no port and
survives either restarting. A missing file means no vacation. A file that exists but
cannot be read counts as vacation: when in doubt, keep.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from vidette.paths import write_private

VACATION_FILE = "vacation-mode.json"


@dataclass(frozen=True)
class Vacation:
    since: float  # epoch seconds
    by: str  # who switched it on: "telegram", "cli"


def vacation_path(database: Path) -> Path:
    """Where it lives: next to serve's database, like incident-mode.json."""
    return database.expanduser().parent / VACATION_FILE


def read_vacation(path: Path) -> Vacation | None:
    """The vacation in force, or None. Unreadable but present: on (since unknown, 0)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return Vacation(since=0.0, by="unreadable file")
    try:
        data = json.loads(text)
        return Vacation(since=float(data["since"]), by=str(data.get("by") or "?"))
    except (ValueError, KeyError, TypeError):
        return Vacation(since=0.0, by="unreadable file")


def set_vacation(path: Path, on: bool, *, by: str, now: float | None = None) -> Vacation | None:
    """Switch it on (keeping an earlier `since`) or off. Returns what is in force now."""
    if not on:
        path.unlink(missing_ok=True)
        return None
    current = read_vacation(path)
    if current is not None and current.since > 0:
        return current
    vacation = Vacation(since=time.time() if now is None else now, by=by)
    write_private(path, (json.dumps(asdict(vacation)) + "\n").encode("utf-8"))
    return vacation
