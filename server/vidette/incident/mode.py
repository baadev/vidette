"""Incident mode (ADR-0022): after an alert, every camera of the site keeps what it sees.

    vidette serve: an alert ─▶ incident-mode.json {since, until, event, camera, level,
        record_from}
    vidette collect (every camera): reads it ─▶ until `until`, every woken stream is kept
        whole as clips (no motion gate, no minimum length), and a continuous camera keeps
        the stretches its motion gate did not cut, from `record_from` (`incident.keep_before`
        before the alert, ADR-0048) as far as its ring still holds them
    vidette serve: the pre-filter never skips a clip from those minutes, and the judge is
        told what the alert was
    vidette serve: an early alert the whole clip dismissed ─▶ the mode it alone started
        ends now (ADR-0038: there is no incident to keep evidence of)

A plain file next to serve's database, written atomically: the collectors are separate
processes (one per camera) that already read serve's config for `--prune-oldest`; a file
needs no port, no auth and survives either side restarting. A missing, unreadable or
expired file means no incident: incident mode can only ever keep more, never less.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

INCIDENT_FILE = "incident-mode.json"
CHECK_EVERY_S = 1.0  # the collectors look at the file at most this often


@dataclass(frozen=True)
class IncidentMode:
    since: float  # epoch seconds: the alert's moment (its clip's start)
    until: float  # every camera keeps everything until then
    event_id: str  # the alert that started it
    camera: str
    level: str | None = None
    label: str | None = None  # the alert's scenario
    # what the cameras keep from (ADR-0048): before `since`, out of their rings. Only the
    # collectors read it; `since` stays the alert's moment for the judge and the merge.
    record_from: float | None = None

    @property
    def keep_from(self) -> float:
        return self.since if self.record_from is None else min(self.since, self.record_from)

    def active(self, now: float) -> bool:
        return now < self.until

    def extended(self, other: IncidentMode) -> IncidentMode:
        """One incident mode for two alerts: the earliest start, the latest end; the
        newer alert names it."""
        return IncidentMode(
            since=min(self.since, other.since),
            until=max(self.until, other.until),
            event_id=other.event_id,
            camera=other.camera,
            level=other.level,
            label=other.label,
            record_from=min(self.keep_from, other.keep_from),
        )


def incident_path(database: Path) -> Path:
    """Where serve writes it and the collectors look: next to serve's database."""
    return database.expanduser().parent / INCIDENT_FILE


def read_incident(path: Path) -> IncidentMode | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return IncidentMode(
            since=float(data["since"]),
            until=float(data["until"]),
            event_id=str(data["event_id"]),
            camera=str(data["camera"]),
            level=None if data.get("level") is None else str(data["level"]),
            label=None if data.get("label") is None else str(data["label"]),
            record_from=None if data.get("record_from") is None else float(data["record_from"]),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_incident(path: Path, mode: IncidentMode, *, now: float | None = None) -> IncidentMode:
    """Write `mode`, merged with one still active in the file (two alerts a minute apart
    are one incident). Returns what was written."""
    current = read_incident(path)
    clock = time.time() if now is None else now
    if current is not None and current.active(clock):
        mode = current.extended(mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(mode)) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(path)
    return mode


def end_incident(path: Path, event_id: str, started_at: float, *, now: float) -> bool:
    """End the incident mode `event_id` started on its own, now: its alert was taken back
    (an early alert the whole clip dismissed, ADR-0038). Nothing changes when another
    alert started or extended it (it names another event, or began before this one), or
    when it is over. Returns whether it ended."""
    current = read_incident(path)
    if (
        current is None
        or not current.active(now)
        or current.event_id != event_id
        or current.since < started_at - 1.0
    ):
        return False
    ended = IncidentMode(
        since=current.since, until=now, event_id=current.event_id, camera=current.camera,
        level=current.level, label=current.label, record_from=current.record_from,
    )  # fmt: skip
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(ended)) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(path)
    return True


class IncidentWatch:
    """The collector's view of the file: re-read when it changed, at most every second."""

    def __init__(self, path: Path | None, *, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self._clock = clock
        self._checked = float("-inf")
        self._stamp: tuple[int, int] | None = None
        self._mode: IncidentMode | None = None

    def active(self) -> IncidentMode | None:
        """The incident mode in force now, or None."""
        if self.path is None:
            return None
        now = time.monotonic()
        if now - self._checked >= CHECK_EVERY_S:
            self._checked = now
            try:
                stat = self.path.stat()
                stamp = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                stamp = None
            if stamp != self._stamp:
                self._stamp = stamp
                self._mode = None if stamp is None else read_incident(self.path)
        mode = self._mode
        return mode if mode is not None and mode.active(self._clock()) else None
