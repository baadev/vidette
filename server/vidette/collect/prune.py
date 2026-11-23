"""`vidette collect --prune-oldest`: room under `--max-size` by deleting the oldest clips
nobody needs, instead of going blind.

Without it, a dataset folder that reaches its cap stops the collector until someone makes
room. With it, once the folder is past `PRUNE_AT` (95 %) of the cap, the oldest clips go,
each with everything made from it, until the folder is down to `PRUNE_TO` (90 %): one
prune frees about a twentieth of the cap, so it runs now and then, not after every clip.

A new clip beats an old one nobody needs (ADR-0031): the oldest clip that nothing below
needs goes, however young, before a new clip is dropped. A clip is never pruned when any
of these needs it:

- **labels**: an entry of the dataset's `labels.yaml`, whatever its status (a reviewed
  label, a model's draft waiting for review, a numbered entry on a contact sheet);
- **an alert or a mark** in `vidette serve`'s database: the verdict alerted (or the model
  said alert and a rule kept it quiet), the event was confirmed, sent to Telegram, given
  a 👍/👎 or a reason, or starred;
- **the moment of such an event on any camera**: clips that start within
  `NEAR_BEFORE_S` before to `NEAR_AFTER_S` after it (the other cameras of an alert,
  docs/other-cameras.md, with room for a camera whose video arrives late);
- **age**: clips younger than `--prune-min-age` (1 h), so the live verdict has time to
  arrive.

**A verified copy in the archive** (ADR-0040): a clip kept only for being near an alert,
or only for its faces, stops being kept once the archive's target holds a verified copy
of it and it is older than the archive's `keep_local`: near an alert the whole clip may
go, for faces only its video (the face report, key frames and crops stay). Labelled
clips, alerts and marks stay whatever the archive holds. Not on vacation.

**Faces** keep less: a clip with a sighting of an anonymous identity (ADR-0014) or a face
decision about a known person (ADR-0016) keeps its video while it is among the newest
such clips that fit in `FACE_SHARE` (a quarter) of the cap. Past that, when room is
needed, its video and early window go, oldest first like any clip, and its sidecar (the
face report a decision is taken back from), key frames and face crops stay for as long
as the faces need them (an anonymous identity's sightings end with its retention).

Fail safe: when something that says what to keep cannot be read (a `labels.yaml` that does
not parse, a database that will not open), nothing is pruned and the collector stops at
the cap as it did before, saying why. A pruned clip goes with its sidecar, key frames
(`frames/<id>/`), face crops (`faces/<id>/`) and early window (`.early/<id>.*`); the
continuous ring and contact sheets are never touched (a sheet shows labelled entries,
which are kept). `vidette serve` keeps its event row: its clip link then answers "Clip not
available", as for any clip gone from a clip folder.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from vidette.archive import manifest
from vidette.archive.manifest import copied_ids
from vidette.collect.clips import CLIPS_DIR, EARLY_DIR, FRAMES_DIR
from vidette.collect.disk import FRAMES_RESERVE_BYTES, MIN_CLIP_BYTES, DiskState
from vidette.core.config import PeopleConfig, StorageConfig, _interpolate_node
from vidette.eval.dataset import LABELS_FILE, VIDEO_SUFFIXES
from vidette.units import format_duration, format_size, parse_duration
from vidette.vacation import read_vacation, vacation_path

logger = logging.getLogger(__name__)

PRUNE_AT = 0.95  # share of --max-size that starts a prune
PRUNE_TO = 0.90  # a prune goes down to this share
DEFAULT_MIN_AGE_S = 3600.0  # the newest hour is never pruned: time for the live verdict
FACE_SHARE = 0.25  # the newest clips kept for their faces keep their video in this share
RETRY_S = 60.0  # after a prune that could free nothing, the next try waits this long
NEAR_BEFORE_S = 60.0  # clips this long before an alert's start are its other cameras
NEAR_AFTER_S = 180.0  # … and this long after its end (45 s window plus a late camera)
FACES_DIR = "faces"  # vidette.people.sidecar.FACES_DIR (not imported: the face extra)
IDENTITIES_DB = "identities.db"  # vidette.people.identities.DB_FILE
SERVE_CONFIG_DEFAULT = Path("~/.config/vidette/vidette.yaml")

LABELLED = "labelled"
ALERT = "alert or mark"
NEAR_ALERT = "near an alert"
FACES = "faces"
FACES_TRIMMED = "faces (key frames only)"  # kept for their faces, the video gone
_STRENGTH = {ALERT: 0, LABELLED: 1, NEAR_ALERT: 2, FACES: 3}  # strongest first

_STAMP = re.compile(r"^(\d{8}-\d{6})")


class ProtectionError(Exception):
    """What must be kept cannot be read; the message says what to fix."""


# --- what is in the dataset -----------------------------------------------------------


@dataclass(frozen=True)
class StoredClip:
    id: str
    files: tuple[Path, ...]  # everything in clips/ with this id: video, sidecar
    started_at: float  # the local time in the id, else the oldest file's mtime


def stored_clips(dataset: Path) -> list[StoredClip]:
    """Every clip in `clips/`, oldest first."""
    groups: dict[str, list[Path]] = {}
    try:
        entries = list(os.scandir(dataset / CLIPS_DIR))
    except FileNotFoundError:
        return []
    for entry in entries:
        if entry.name.startswith(".") or not entry.is_file(follow_symlinks=False):
            continue
        clip_id = entry.name.split(".", 1)[0]
        if clip_id:
            groups.setdefault(clip_id, []).append(Path(entry.path))
    clips = []
    for clip_id, files in groups.items():
        started = _stamp(clip_id)
        if started is None:
            started = min(_mtime(path) for path in files)
        # the video before its sidecar: a reader that lists videos never sees half a clip
        files.sort(key=lambda path: (path.name.endswith((".json", ".tmp")), path.name))
        clips.append(StoredClip(clip_id, tuple(files), started))
    clips.sort(key=lambda clip: (clip.started_at, clip.id))
    return clips


def _stamp(clip_id: str) -> float | None:
    match = _STAMP.match(clip_id)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").timestamp()
    except ValueError:
        return None


def _mtime(path: Path) -> float:
    try:
        return path.lstat().st_mtime
    except OSError:
        return time.time()


def clip_parts(dataset: Path, clip: StoredClip) -> list[Path]:
    """The clip's files and everything made from it, in deletion order."""
    return [
        *clip.files,
        dataset / FRAMES_DIR / clip.id,
        dataset / FACES_DIR / clip.id,
        dataset / EARLY_DIR / f"{clip.id}.mp4",
        dataset / EARLY_DIR / f"{clip.id}.json",
    ]


def _bytes(path: Path) -> int:
    try:
        st = path.lstat()
    except OSError:
        return 0
    if not path.is_dir() or path.is_symlink():
        return st.st_size
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size
    return total


def video_parts(dataset: Path, clip: StoredClip) -> list[Path]:
    """What goes when a clip kept for its faces gives up its video: the video and the
    early window; the sidecar (with the face report), key frames and crops stay."""
    return [
        *(path for path in clip.files if path.suffix.lower() in VIDEO_SUFFIXES),
        dataset / EARLY_DIR / f"{clip.id}.mp4",
        dataset / EARLY_DIR / f"{clip.id}.json",
    ]


def has_video(clip: StoredClip) -> bool:
    return any(path.suffix.lower() in VIDEO_SUFFIXES for path in clip.files)


def clip_bytes(dataset: Path, clip: StoredClip) -> int:
    return sum(_bytes(part) for part in clip_parts(dataset, clip))


def video_bytes(dataset: Path, clip: StoredClip) -> int:
    return sum(_bytes(part) for part in video_parts(dataset, clip))


def delete_clip(dataset: Path, clip: StoredClip, *, whole: bool = True) -> None:
    for part in clip_parts(dataset, clip) if whole else video_parts(dataset, clip):
        if part.is_dir() and not part.is_symlink():
            shutil.rmtree(part)
        else:
            part.unlink(missing_ok=True)


# --- what must be kept ----------------------------------------------------------------


@dataclass(frozen=True)
class ServeStores:
    """Where `vidette serve` keeps what refers to clips."""

    config: Path | None  # None: no serve config, only the default people folders
    database: Path | None
    people_dir: Path
    identities_dir: Path
    # the archive (ADR-0040): its target's fingerprint and keep_local, when copies there
    # let kept clips go here; None: they do not
    archive_target: str | None = None
    keep_local_s: float | None = None


@dataclass(frozen=True)
class Release:
    """ADR-0040: a clip kept only for being near an alert, or only for its faces, may go
    here once the archive's target holds a verified copy and it is older than
    `keep_local`. Near an alert the whole clip goes; for faces, only its video."""

    copied: frozenset[str]  # clips with a verified copy on the archive's target
    after_s: float  # keep_local

    def frees(self, reason: str | None, clip: StoredClip, now: float) -> bool:
        return (
            reason in (NEAR_ALERT, FACES)
            and clip.id in self.copied
            and now - clip.started_at > self.after_s
        )


def release_for(dataset: Path, stores: ServeStores) -> Release | None:
    """What the archive's copies let go in `dataset` now (None: nothing; also on
    vacation, when nothing is deleted here for the archive's sake)."""
    if stores.archive_target is None or stores.keep_local_s is None:
        return None
    if stores.database is not None and read_vacation(vacation_path(stores.database)) is not None:
        return None
    copied = manifest.load(dataset, target=stores.archive_target)
    return Release(frozenset(copied), stores.keep_local_s)


def default_serve_config() -> Path | None:
    """$VIDETTE_CONFIG, else ~/.config/vidette/vidette.yaml when it exists."""
    env = os.environ.get("VIDETTE_CONFIG")
    if env:
        return Path(env).expanduser()
    path = SERVE_CONFIG_DEFAULT.expanduser()
    return path if path.is_file() else None


def serve_stores(config: Path | None) -> ServeStores:
    """Read only `storage`, `people` and the archive's target and `keep_local` from
    serve's config (secrets elsewhere in it, such as a bot token from the environment, are
    not needed and not read)."""
    if config is None:
        people = PeopleConfig()
        return ServeStores(None, None, people.dir, people.identities.dir)
    try:
        raw = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ProtectionError(f"cannot read vidette serve's config {config}: {exc}") from None
    if not isinstance(raw, dict):
        raise ProtectionError(f"{config} is not a vidette config (no mapping at the top)")
    picked = {"storage": raw.get("storage") or {}, "people": raw.get("people") or {}}
    missing: set[str] = set()
    interpolated = _interpolate_node(picked, os.environ, missing)
    if missing:
        raise ProtectionError(
            f"{config}: storage or people use unset environment variables: "
            + ", ".join(sorted(missing))
        )
    assert isinstance(interpolated, dict)
    try:
        storage = StorageConfig.model_validate(interpolated["storage"])
        people = PeopleConfig.model_validate(interpolated["people"])
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise ProtectionError(f"{config}: {where}: {first['msg']}") from None
    unset: set[str] = set()  # an archive section that cannot be read lets nothing more go
    archive = _interpolate_node(raw.get("archive") or {}, os.environ, unset)
    target, keep_s = (None, None) if unset else _archive_release(archive)
    return ServeStores(config, storage.database.expanduser(), people.dir, people.identities.dir,
                       archive_target=target, keep_local_s=keep_s)  # fmt: skip


def _archive_release(raw: object) -> tuple[str | None, float | None]:
    """The archive's target fingerprint and keep_local from serve's `archive` section;
    (None, None) when it is off, keeps everything here, or cannot be read (fail safe:
    nothing more goes)."""
    from vidette.archive.target import ArchiveError, parse_target

    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return None, None
    target, keep = raw.get("target"), str(raw.get("keep_local") or "forever")
    if not isinstance(target, str) or not target or keep == "forever":
        return None, None
    try:
        options = raw.get("ssh_options")
        found = parse_target(target, options if isinstance(options, list) else None)
        return found.fingerprint, parse_duration(keep)
    except (ArchiveError, ValueError):
        return None, None


class _Places:
    """Which paths name a clip of this dataset: `<dataset>/clips/<id>.*` or
    `<dataset>/.early/<id>.*`, by the real path or, failing that, by the folder names
    (a path written by a process with another working directory or `~` still counts;
    a false match only keeps a clip longer)."""

    def __init__(self, dataset: Path) -> None:
        self._real = {
            os.path.realpath(dataset / CLIPS_DIR),
            os.path.realpath(dataset / EARLY_DIR),
        }
        self._name = dataset.name
        self._cache: dict[str, bool] = {}

    def clip_id(self, raw: object) -> str | None:
        if not isinstance(raw, str) or not raw:
            return None
        parent, name = os.path.split(raw)
        mine = self._cache.get(parent)
        if mine is None:
            folder, sub = os.path.split(parent)
            mine = os.path.realpath(os.path.expanduser(parent)) in self._real or (
                sub in (CLIPS_DIR, EARLY_DIR) and os.path.basename(folder) == self._name
            )
            self._cache[parent] = mine
        clip_id = name.split(".", 1)[0]
        return clip_id if mine and clip_id else None


@dataclass
class Protection:
    ids: dict[str, str] = field(default_factory=dict)  # clip id → why it is kept
    windows: list[tuple[float, float]] = field(default_factory=list)  # near an alert
    sources: list[str] = field(default_factory=list)  # what was read, for the log

    def add(self, clip_id: str | None, reason: str) -> None:
        """Keep `clip_id` for `reason`; a clip kept for several counts under the strongest
        (faces are the weakest: they keep less than the whole clip)."""
        if not clip_id:
            return
        held = self.ids.get(clip_id)
        if held is None or _STRENGTH[reason] < _STRENGTH[held]:
            self.ids[clip_id] = reason

    def reason(self, clip: StoredClip, span_s: float) -> str | None:
        found = self.ids.get(clip.id)
        if found is not None and found != FACES:
            return found
        start, end = clip.started_at, clip.started_at + span_s
        for low, high in self.windows:
            if start <= high and end >= low:
                return NEAR_ALERT
        return found


def load_protection(dataset: Path, stores: ServeStores) -> Protection:
    """Everything that says which clips of `dataset` to keep. Raises ProtectionError when
    a source exists but cannot be read: then nothing may be pruned."""
    keep = Protection()  # a clip kept for several reasons is counted under the strongest
    places = _Places(dataset)
    event_refs, clip_refs = _people_refs(stores.people_dir, keep)
    if stores.database is not None:
        _serve_events(stores.database, places, keep, event_refs)
    elif event_refs:
        raise ProtectionError(
            f"face decisions in {stores.people_dir} name vidette serve events; pass "
            "--serve-config so their clips can be found"
        )
    _labels(dataset, keep)
    for clip_id in clip_refs:
        keep.add(clip_id, FACES)
    _sightings(stores.identities_dir / IDENTITIES_DB, places, keep)
    return keep


def _labels(dataset: Path, keep: Protection) -> None:
    path = dataset / LABELS_FILE
    if not path.exists():
        return
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ProtectionError(f"{path} cannot be read ({exc}); fix it first") from None
    entries = data.get("entries") if isinstance(data, dict) else None
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise ProtectionError(f"{path}: `entries` is not a list; fix it first")
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        keep.add(str(entry.get("id") or ""), LABELLED)
        media = entry.get("media")
        for item in media if isinstance(media, list) else []:
            if isinstance(item, str) and item.startswith(f"{CLIPS_DIR}/"):
                keep.add(item.removeprefix(f"{CLIPS_DIR}/").split(".", 1)[0], LABELLED)
    keep.sources.append(str(path))


def _people_refs(people_dir: Path, keep: Protection) -> tuple[set[str], set[str]]:
    """Clips and events named by face decisions (ADR-0016): a confirmed face's source
    `confirmed:clip:<id>#n` / `confirmed:event:<id>#n`, a rejection's `where`."""
    events: set[str] = set()
    clips: set[str] = set()
    if not people_dir.is_dir():
        return events, clips

    def note(where: object) -> None:
        if not isinstance(where, str):
            return
        kind, _, ident = where.partition(":")
        ident = ident.split("#", 1)[0]
        if kind == "clip" and ident:
            clips.add(ident)
        elif kind == "event" and ident:
            events.add(ident)

    try:
        folders = [child for child in people_dir.iterdir() if child.is_dir()]
    except OSError as exc:
        raise ProtectionError(f"cannot list {people_dir}: {exc}") from None
    for folder in folders:
        for name in ("faces.json", "person.json"):
            path = folder / name
            if not path.exists():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ProtectionError(f"cannot read {path}: {exc}") from None
            if not isinstance(data, dict):
                continue
            for face in data.get("faces") or []:
                source = face.get("source") if isinstance(face, dict) else None
                if isinstance(source, str) and source.startswith("confirmed:"):
                    note(source.removeprefix("confirmed:"))
            for rejection in data.get("rejected") or []:
                if isinstance(rejection, dict):
                    note(rejection.get("where"))
    keep.sources.append(str(people_dir))
    return events, clips


def _connect_ro(path: Path) -> sqlite3.Connection:
    """Read-only, never creating the file; waits for a writer instead of failing."""
    uri = path.expanduser().resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def _tables(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(row[0]) for row in rows}


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}


def notable(row: sqlite3.Row | dict[str, Any], telegram: set[str]) -> bool:
    """An event someone was told about or said something about."""
    if row["state"] == "confirmed" or row["feedback"] or row["favorite"] or row["id"] in telegram:
        return True
    raw = row["intent"]
    if not raw:
        return False
    try:
        intent = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(intent, dict):
        return False
    if intent.get("review"):
        return True
    verdicts = intent.get("verdicts")
    return any(
        isinstance(verdict, dict)
        and (verdict.get("alert") is True or verdict.get("model_said_alert") is True)
        for verdict in (verdicts if isinstance(verdicts, list) else [])
    )


def _serve_events(database: Path, places: _Places, keep: Protection, wanted: set[str]) -> None:
    if not database.is_file():
        raise ProtectionError(
            f"vidette serve's database {database} does not exist; start vidette serve once "
            "or point --serve-config at the right config"
        )
    try:
        connection = _connect_ro(database)
    except sqlite3.Error as exc:
        raise ProtectionError(f"cannot open {database}: {exc}") from None
    try:
        tables = _tables(connection)
        if "events" not in tables:
            raise ProtectionError(f"{database} has no events table: not vidette's database")
        columns = _columns(connection, "events")
        pick = [
            "id", "started_at", "ended_at", "state", "feedback", "intent",
            "favorite" if "favorite" in columns else "0 AS favorite",
            "source_ref" if "source_ref" in columns else "NULL AS source_ref",
            "clip_path",
        ]  # fmt: skip
        telegram: set[str] = set()
        if "telegram_messages" in tables:
            telegram = {
                str(row[0])
                for row in connection.execute(
                    "SELECT DISTINCT event_id FROM telegram_messages WHERE event_id IS NOT NULL"
                )
            }
        # A loose filter in SQL (a superset), the exact rule in Python (`notable`).
        query = (
            f"SELECT {', '.join(pick)} FROM events WHERE state = 'confirmed' "
            "OR feedback IS NOT NULL OR instr(intent, 'true') > 0 "
            "OR instr(intent, '\"review\"') > 0"
            + (" OR favorite != 0" if "favorite" in columns else "")
        )
        rows = list(connection.execute(query))
        if telegram:
            marks = ",".join("?" * len(telegram))
            rows += connection.execute(
                f"SELECT {', '.join(pick)} FROM events WHERE id IN ({marks})", sorted(telegram)
            ).fetchall()
        for row in rows:
            if not notable(row, telegram):
                continue
            for raw in (row["source_ref"], row["clip_path"]):
                keep.add(places.clip_id(raw), ALERT)
            start = float(row["started_at"])
            end = float(row["ended_at"]) if row["ended_at"] is not None else start
            keep.windows.append((start - NEAR_BEFORE_S, end + NEAR_AFTER_S))
        if wanted:
            marks = ",".join("?" * len(wanted))
            for row in connection.execute(
                f"SELECT {', '.join(pick)} FROM events WHERE id IN ({marks})", sorted(wanted)
            ):
                for raw in (row["source_ref"], row["clip_path"]):
                    keep.add(places.clip_id(raw), FACES)
    except sqlite3.Error as exc:
        raise ProtectionError(f"cannot read {database}: {exc}") from None
    finally:
        connection.close()
    keep.sources.append(str(database))


def _sightings(database: Path, places: _Places, keep: Protection) -> None:
    """Clips with a sighting of an anonymous identity (ADR-0014); no file: no sightings."""
    if not database.is_file():
        return
    try:
        connection = _connect_ro(database)
        try:
            if "sightings" not in _tables(connection):
                return
            for row in connection.execute("SELECT source_id, clip FROM sightings"):
                keep.add(places.clip_id(row["source_id"]), FACES)
                keep.add(places.clip_id(row["clip"]), FACES)
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise ProtectionError(f"cannot read {database}: {exc}") from None
    keep.sources.append(str(database))


# --- the plan and the prune -----------------------------------------------------------


@dataclass(frozen=True)
class Victim:
    clip: StoredClip
    size: int  # the bytes it frees
    whole: bool  # the whole clip; False: the video of a clip kept for its faces


@dataclass
class PrunePlan:
    victims: list[Victim]  # oldest first
    protected: Counter[str]  # why → clips kept for it
    young: int  # clips too young to prune
    kept_oldest: StoredClip | None  # the oldest clip that stays (a trimmed one too)

    @property
    def freed_bytes(self) -> int:
        return sum(victim.size for victim in self.victims)


def plan(
    dataset: Path,
    keep: Protection,
    *,
    free_bytes: float,
    now: float,
    min_age_s: float,
    span_s: float,
    face_bytes: float = float("inf"),
    copied: set[str] | None = None,
    release: Release | None = None,
) -> PrunePlan:
    """The oldest prunable clips that free at least `free_bytes` (all of them for inf):
    whole clips nothing needs, and the video of clips kept for their faces beyond the
    newest `face_bytes` of such videos. Nothing younger than `min_age_s` is touched.
    Clips in `copied` (a verified archive copy exists, ADR-0035) go first: deleting them
    loses nothing. With `release` (ADR-0040), a clip kept only near an alert with an old
    enough copy counts as needed by nothing, and one kept for faces gives up its video."""
    clips = stored_clips(dataset)
    why = {clip.id: keep.reason(clip, span_s) for clip in clips}
    over: set[str] = set()  # kept for faces, but past the share: the video may go
    for clip in clips if release is not None else []:
        if release is not None and release.frees(why[clip.id], clip, now):
            if why[clip.id] == FACES:
                over.add(clip.id)
            else:
                why[clip.id] = None
    used = 0
    for clip in reversed(clips):  # newest first
        if why[clip.id] == FACES and has_video(clip) and clip.id not in over:
            used += video_bytes(dataset, clip)
            if used > face_bytes:
                over.add(clip.id)
    victims: list[Victim] = []
    protected: Counter[str] = Counter()
    young = 0
    freed = 0
    ordered = clips
    if copied:
        ordered = sorted(clips, key=lambda clip: (clip.id not in copied, clip.started_at, clip.id))
    for clip in ordered:
        reason = why[clip.id]
        if reason == FACES and clip.id not in over:
            protected[FACES if has_video(clip) else FACES_TRIMMED] += 1
        elif reason is not None and reason != FACES:
            protected[reason] += 1
        elif now - clip.started_at < min_age_s:
            young += 1
        elif freed < free_bytes:
            whole = reason is None
            size = clip_bytes(dataset, clip) if whole else video_bytes(dataset, clip)
            victims.append(Victim(clip, size, whole))
            freed += size
            if whole:
                continue
            protected[FACES_TRIMMED] += 1
        elif reason == FACES:
            protected[FACES] += 1
    gone = {victim.clip.id for victim in victims if victim.whole}
    kept_oldest = next((clip for clip in clips if clip.id not in gone), None)
    victims.sort(key=lambda victim: (victim.clip.started_at, victim.clip.id))
    return PrunePlan(victims, protected, young, kept_oldest)


@dataclass(frozen=True)
class PruneSettings:
    serve_config: Path | None = None  # None: no serve database, default people folders
    min_age_s: float = DEFAULT_MIN_AGE_S
    span_s: float = 120.0  # the longest a clip can be (--max), for "near an alert"
    face_share: float = FACE_SHARE  # of the cap, for the videos of clips kept for faces


@dataclass(frozen=True)
class PruneResult:
    pruned: int  # whole clips
    freed_bytes: int
    before_bytes: int
    cap_bytes: int
    newest_pruned: float | None
    kept_oldest: float | None
    protected: dict[str, int]
    young: int
    min_age_s: float
    error: str | None = None
    trimmed: int = 0  # clips kept for their faces that gave up their video

    def kept_summary(self) -> str:
        parts = [f"{count} {why}" for why, count in sorted(self.protected.items())]
        parts.append(f"{self.young} younger than {format_duration(self.min_age_s)}")
        return ", ".join(parts)

    def line(self) -> str:
        after = self.before_bytes - self.freed_bytes
        trimmed = f" and the video of {self.trimmed} kept for faces" if self.trimmed else ""
        return (
            f"pruned {self.pruned} oldest clip(s){trimmed} up to {_when(self.newest_pruned)}, "
            f"{format_size(self.freed_bytes)} freed · dataset {format_size(self.before_bytes)}"
            f" → {format_size(after)} of {format_size(self.cap_bytes)} (--max-size) · oldest "
            f"kept {_when(self.kept_oldest)} · kept: {self.kept_summary()}"
        )

    def why_nothing(self) -> str:
        if self.error is not None:
            return f"nothing pruned: {self.error}"
        return f"nothing left to prune (kept: {self.kept_summary()})"


def _when(at: float | None) -> str:
    return "-" if at is None else datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")


class Pruner:
    """Decides when a dataset needs room and makes it; never raises."""

    def __init__(
        self,
        dataset: Path,
        settings: PruneSettings,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.dataset = dataset
        self.settings = settings
        self._clock = clock
        self._futile_at: float | None = None
        self.note: str | None = None  # why the last try freed nothing, while it matters

    @staticmethod
    def wanted(disk: DiskState, need_bytes: int = 0) -> bool:
        """Is the folder close enough to its cap to prune?"""
        cap = disk.limits.max_dataset_bytes
        room = cap - disk.dataset_bytes
        return room < max(cap - int(cap * PRUNE_AT), 2 * MIN_CLIP_BYTES + FRAMES_RESERVE_BYTES,
                          need_bytes)  # fmt: skip

    def due(self) -> bool:
        return self._futile_at is None or self._clock() - self._futile_at >= RETRY_S

    def settle(self) -> None:
        """The folder is under the threshold again: forget an earlier futile try."""
        self._futile_at = None
        self.note = None

    def stores(self) -> ServeStores:
        return serve_stores(self.settings.serve_config)

    def describe(self, cap_bytes: int) -> str:
        try:
            stores = self.stores()
        except ProtectionError as exc:
            return f"pruning on, but it will not run until this is fixed: {exc}"
        serve = (
            f"clips vidette serve alerted on or that were marked, and the other cameras at "
            f"that moment ({stores.config})"
            if stores.config is not None
            else "no vidette serve config (--serve-config): its alerts are not known here"
        )
        return (
            f"pruning on: past {format_size(cap_bytes * PRUNE_AT)} the oldest clips go until "
            f"{format_size(cap_bytes * PRUNE_TO)}; kept: labelled clips, {serve}, clips "
            f"younger than {format_duration(self.settings.min_age_s)}; clips with faces keep "
            f"their video in {format_size(cap_bytes * self.settings.face_share)}, then their "
            "key frames and report"
            + (
                f"; near an alert or for faces only until the archive holds a copy and they "
                f"are older than {format_duration(stores.keep_local_s)}"
                if stores.keep_local_s is not None
                else ""
            )
        )

    def preview(self, disk: DiskState) -> str:
        """What a prune would see now (for --check); deletes nothing."""
        try:
            stores = self.stores()
            keep = load_protection(self.dataset, stores)
        except ProtectionError as exc:
            return f"on, but nothing can be pruned: {exc}"
        cap = disk.limits.max_dataset_bytes
        found = plan(self.dataset, keep, free_bytes=float("inf"), now=self._clock(),
                     min_age_s=self.settings.min_age_s, span_s=self.settings.span_s,
                     face_bytes=cap * self.settings.face_share,
                     release=release_for(self.dataset, stores))  # fmt: skip
        result = self._result(found, disk, error=None)
        videos = f" and the video of {result.trimmed} kept for faces" if result.trimmed else ""
        return (
            f"on: past {format_size(cap * PRUNE_AT)} the oldest clips go until "
            f"{format_size(cap * PRUNE_TO)}; {result.pruned} clip(s){videos}, "
            f"{format_size(found.freed_bytes)} could go now · kept: {result.kept_summary()}"
        )

    def run(self, disk: DiskState) -> PruneResult:
        """Prune down to PRUNE_TO of the cap. Blocking (call it in a thread)."""
        cap = disk.limits.max_dataset_bytes
        target = int(cap * PRUNE_TO)
        try:
            stores = self.stores()
            keep = load_protection(self.dataset, stores)
            now = self._clock()
            found = plan(
                self.dataset,
                keep,
                free_bytes=disk.dataset_bytes - target,
                now=now,
                min_age_s=self.settings.min_age_s,
                span_s=self.settings.span_s,
                face_bytes=cap * self.settings.face_share,
                copied=copied_ids(self.dataset),
                release=release_for(self.dataset, stores),
            )
        except ProtectionError as exc:
            return self._done(self._result(None, disk, error=str(exc)))
        except Exception as exc:  # crash containment: a prune never stops the collector
            logger.exception("pruning failed")
            return self._done(self._result(None, disk, error=f"pruning failed: {exc}"))
        pruned: list[Victim] = []
        for victim in found.victims:
            try:
                delete_clip(self.dataset, victim.clip, whole=victim.whole)
            except OSError as exc:
                logger.warning("could not delete clip %s: %s", victim.clip.id, exc)
                found.kept_oldest = _older(found.kept_oldest, victim.clip)
                continue
            pruned.append(victim)
        found.victims = pruned
        return self._done(self._result(found, disk, error=None))

    def _result(
        self, found: PrunePlan | None, disk: DiskState, *, error: str | None
    ) -> PruneResult:
        victims = found.victims if found is not None else []
        return PruneResult(
            pruned=sum(1 for victim in victims if victim.whole),
            trimmed=sum(1 for victim in victims if not victim.whole),
            freed_bytes=sum(victim.size for victim in victims),
            before_bytes=disk.dataset_bytes,
            cap_bytes=disk.limits.max_dataset_bytes,
            newest_pruned=victims[-1].clip.started_at if victims else None,
            kept_oldest=(
                found.kept_oldest.started_at
                if found is not None and found.kept_oldest is not None
                else None
            ),
            protected=dict(found.protected) if found is not None else {},
            young=found.young if found is not None else 0,
            min_age_s=self.settings.min_age_s,
            error=error,
        )

    def _done(self, result: PruneResult) -> PruneResult:
        if result.pruned or result.trimmed:
            self._futile_at = None
            self.note = None
        else:
            self._futile_at = self._clock()
            self.note = result.why_nothing()
        return result


def _older(current: StoredClip | None, clip: StoredClip) -> StoredClip:
    return clip if current is None or clip.started_at < current.started_at else current
