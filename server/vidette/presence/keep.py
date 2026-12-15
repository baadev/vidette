"""What serve asks a camera's collector to keep while a person stands still (ADR-0051).

    vidette serve (the presence watch): the person still there ─▶ presence.json
        {"cameras": {"street": {stay, since, until, chunk_s}}}
    vidette collect (that camera only): reads it ─▶ the stretches its motion gate did
        not cut, from `since` to `until`, kept out of the ring as clips of `chunk_s`
        ("presence watch: a person standing still")

A plain file next to serve's database, written atomically, like incident mode's
(vidette.incident.mode): the collectors already find serve's database through
`--serve-config`. `until` is a lease: serve moves it on with every look that still
finds the person, sets it to their last sighting when they leave, and when serve stops
it runs out by itself. A missing, unreadable or expired file keeps nothing more.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

PRESENCE_FILE = "presence.json"
CHECK_EVERY_S = 1.0  # the collectors look at the file at most this often
# An entry whose `until` has passed is still read this long, so the collector keeps the
# last stretch up to it (serve sets `until` back to the last sighting when a stay ends)
LINGER_S = 180.0
FORGET_S = 3600.0  # entries that ended this long ago are dropped when the file is written
# The stop reason of a clip kept this way (vidette.collect.clips sidecars): serve never
# judges it on its own, only as part of the stay (vidette.presence.service)
PRESENCE_STRETCH = "presence watch: a person standing still"


@dataclass(frozen=True)
class PresenceKeep:
    camera: str
    stay: str  # the stay's id: a collector keeps each stay's stretches once
    since: float  # keep from here (epoch seconds): the end of the clip that started it
    until: float  # and up to here: a lease while the person is still there
    chunk_s: float = 60.0  # in clips this long

    def active(self, now: float) -> bool:
        return now < self.until


def presence_path(database: Path) -> Path:
    """Where serve writes it and the collectors look: next to serve's database."""
    return database.expanduser().parent / PRESENCE_FILE


def read_keeps(path: Path) -> dict[str, PresenceKeep]:
    """Every camera's entry; empty when the file is missing or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        cameras = data["cameras"]
        if not isinstance(cameras, dict):
            return {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    found: dict[str, PresenceKeep] = {}
    for camera, raw in cameras.items():
        try:
            found[str(camera)] = PresenceKeep(
                camera=str(camera),
                stay=str(raw["stay"]),
                since=float(raw["since"]),
                until=float(raw["until"]),
                chunk_s=max(5.0, float(raw.get("chunk_s", 60.0))),
            )
        except (KeyError, TypeError, ValueError):
            continue
    return found


def write_keep(path: Path, keep: PresenceKeep, *, now: float | None = None) -> None:
    """Write `keep` as its camera's entry; the other cameras' entries stay (those that
    ended over FORGET_S ago are dropped)."""
    clock = time.time() if now is None else now
    entries = {
        camera: entry
        for camera, entry in read_keeps(path).items()
        if camera != keep.camera and clock - entry.until < FORGET_S
    }
    entries[keep.camera] = keep
    payload = {"cameras": {camera: asdict(entry) for camera, entry in entries.items()}}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(path)


class KeepWatch:
    """A collector's view of the file: re-read when it changed, at most every second."""

    def __init__(
        self, path: Path | None, camera: str, *, clock: Callable[[], float] = time.time
    ) -> None:
        self.path = path
        self.camera = camera
        self._clock = clock
        self._checked = float("-inf")
        self._stamp: tuple[int, int] | None = None
        self._keep: PresenceKeep | None = None

    def current(self) -> PresenceKeep | None:
        """This camera's entry while it is in force or ended less than LINGER_S ago."""
        if self.path is None:
            return None
        mono = time.monotonic()
        if mono - self._checked >= CHECK_EVERY_S:
            self._checked = mono
            try:
                stat = self.path.stat()
                stamp = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                stamp = None
            if stamp != self._stamp:
                self._stamp = stamp
                self._keep = None if stamp is None else read_keeps(self.path).get(self.camera)
        keep = self._keep
        if keep is None or self._clock() - keep.until > LINGER_S:
            return None
        return keep
