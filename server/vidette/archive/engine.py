"""One archive run: prune the target, copy what is new, delete what is copied and old here.

    lock (archive.lock next to serve's database: one run at a time)
    target: delete day folders older than keep_days, then the oldest past max_size
            (not on vacation); clean `.part` files left by a cut-off run
    copy:   every clip with video older than `settle` and not in the manifest, oldest
            first, across all cameras, at the rate cap, while the window lasts (any time
            on vacation) and the target keeps `min_free`
    local:  clips older than `keep_local` that have a verified copy and that nothing else
            keeps (the rules of --prune-oldest) are deleted (not on vacation)
    state:  archive-state.json next to the database, for /status and the next run

Never raises for a clip: a failed copy is counted and the run goes on; three failures in
a row stop it (the target is probably gone) until the next run.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from vidette.archive import manifest
from vidette.archive.pack import Member, find_age, packed_stream, unpack
from vidette.archive.target import (
    CHUNK,
    KEPT_DIR,
    ArchiveError,
    Target,
    Throttle,
    check_rel,
    parse_target,
)
from vidette.collect.clips import CLIPS_DIR, FRAMES_DIR
from vidette.collect.prune import (
    FACES_DIR,
    ProtectionError,
    ServeStores,
    StoredClip,
    clip_bytes,
    delete_clip,
    has_video,
    load_protection,
    stored_clips,
)
from vidette.core.config import ArchiveConfig, VidetteConfig, in_window, window_minutes
from vidette.paths import write_private
from vidette.units import format_size, parse_duration, parse_size
from vidette.vacation import Vacation, read_vacation, vacation_path

logger = logging.getLogger(__name__)

STATE_FILE = "archive-state.json"
LOCK_FILE = "archive.lock"
KEPT_LOG = "archive-kept.json"
MAX_FAILURES_IN_A_ROW = 3
RECHECK_SPACE_EVERY = 2_000_000_000  # bytes sent between two looks at the target's room
NEAR_SPAN_S = 120.0  # the longest clip, for "near an alert" (as --prune-oldest)


@dataclass(frozen=True)
class Dataset:
    path: Path
    camera: str


def datasets(config: VidetteConfig) -> list[Dataset]:
    """`archive.datasets`, else every clip folder and every camera added in the web app."""
    found: list[Dataset] = []
    seen: set[Path] = set()
    by_path = {f.path.expanduser().resolve(): f.camera for f in config.clip_folders}
    paths = [p.expanduser() for p in config.archive.datasets] or [
        f.path.expanduser() for f in config.clip_folders
    ]
    if not config.archive.datasets:
        managed = (config.managed_cameras.dir or config.storage.media_dir / "cameras").expanduser()
        with contextlib.suppress(OSError):
            paths += sorted(p for p in managed.iterdir() if (p / CLIPS_DIR).is_dir())
    for path in paths:
        real = path.resolve()
        if real in seen:
            continue
        seen.add(real)
        found.append(Dataset(path, by_path.get(real, path.name)))
    return found


def state_dir(config: VidetteConfig) -> Path:
    return config.storage.database.expanduser().parent


def read_state(config: VidetteConfig) -> dict[str, Any]:
    try:
        data = json.loads((state_dir(config) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(config: VidetteConfig, data: dict[str, Any]) -> None:
    with contextlib.suppress(OSError):
        write_private(state_dir(config) / STATE_FILE, (json.dumps(data, indent=2) + "\n").encode())


def recipient_of(archive: ArchiveConfig) -> str | None:
    if not archive.encrypt:
        return None
    if archive.recipient:
        return archive.recipient
    assert archive.recipient_file is not None  # the config says one of the two
    try:
        lines = archive.recipient_file.expanduser().read_text(encoding="utf-8").split()
    except OSError as exc:
        raise ArchiveError(f"archive.recipient_file: {exc}") from None
    keys = [word for word in lines if word.startswith("age1")]
    if not keys:
        raise ArchiveError(f"{archive.recipient_file} holds no age public key (age1…)")
    return keys[0]


def _day(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%Y-%m-%d")


def _midnight(day: str) -> float:
    return datetime.strptime(day, "%Y-%m-%d").timestamp()


@dataclass
class RunReport:
    started: float
    ended: float | None = None
    vacation: bool = False
    copied: int = 0
    copied_bytes: int = 0
    failed: int = 0
    left: int = 0  # clips still waiting for a copy when the run ended
    too_old: int = 0  # older than keep_days: not copied (they would go at once)
    removed_days: list[str] = field(default_factory=list)
    local_deleted: int = 0
    local_freed: int = 0
    target_free: int | None = None
    target_bytes: int | None = None
    target_days: int = 0
    oldest_day: str | None = None
    kept_bytes: int = 0
    stopped: str | None = None  # why it ended before copying everything
    error: str | None = None
    notes: list[str] = field(default_factory=list)

    def line(self) -> str:
        parts = [
            f"copied {self.copied} clip(s), {format_size(self.copied_bytes)}",
            f"{self.failed} failed" if self.failed else "",
            f"{self.left} left for the next run" if self.left else "",
            f"target: {self.target_days} day folder(s), {format_size(self.target_bytes or 0)}, "
            f"{format_size(self.target_free or 0)} free",
            f"removed there: {', '.join(self.removed_days)}" if self.removed_days else "",
            f"deleted here: {self.local_deleted} clip(s), {format_size(self.local_freed)}"
            if self.local_deleted
            else "",
            "on vacation: nothing deleted" if self.vacation else "",
            f"stopped: {self.stopped}" if self.stopped else "",
            f"error: {self.error}" if self.error else "",
        ]
        return " · ".join(part for part in parts if part)


class Archiver:
    """The archive of one server config. Blocking: run it in a thread."""

    def __init__(
        self,
        config: VidetteConfig,
        *,
        target: Target | None = None,
        clock: Callable[[], float] = time.time,
        stop: threading.Event | None = None,
    ) -> None:
        archive = config.archive
        if not archive.target and target is None:
            raise ArchiveError("archive.target is not set")
        self.config = config
        self.archive = archive
        self.target = target or parse_target(archive.target or "", archive.ssh_options)
        self.age = find_age(archive.age) if archive.encrypt else None
        self.recipient = recipient_of(archive)
        self._clock = clock
        self.stop = stop or threading.Event()

    # --- what is in force --------------------------------------------------------------

    def vacation(self) -> Vacation | None:
        return read_vacation(vacation_path(self.config.storage.database))

    def in_window(self, at: float) -> bool:
        local = datetime.fromtimestamp(at)
        window = window_minutes(self.archive.window, "archive.window")
        return in_window(window, local.hour * 60 + local.minute)

    def _rate(self, at: float) -> float:
        text = self.archive.bandwidth
        if self.vacation() is not None and not self.in_window(at):
            text = self.archive.vacation_bandwidth
        return float(parse_size(text))

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        path = state_dir(self.config) / LOCK_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ArchiveError("another archive run is in progress") from None
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    # --- one run ------------------------------------------------------------------------

    def run(self, *, ignore_window: bool = False, dry_run: bool = False) -> RunReport:
        now = self._clock()
        vacation = self.vacation()
        report = RunReport(started=now, vacation=vacation is not None)
        state = read_state(self.config)
        state.update({"running": True, "started": now, "target": self.target.label})
        if not dry_run:
            _write_state(self.config, state)
        try:
            with self._locked():
                self._run(report, ignore_window=ignore_window, dry_run=dry_run)
        except ArchiveError as exc:
            report.error = str(exc)
        except Exception as exc:  # crash containment: the next run tries again
            logger.exception("archive run failed")
            report.error = f"{type(exc).__name__}: {exc}"
        report.ended = self._clock()
        if not dry_run:
            state.update({"running": False, "last": asdict(report)})
            if report.error is None and report.stopped is None:
                state["last_complete"] = report.ended
            _write_state(self.config, state)
        return report

    def _run(self, report: RunReport, *, ignore_window: bool, dry_run: bool) -> None:
        archive = self.archive
        now = report.started
        cutoff_day = _day(now - (archive.keep_days - 1) * 86400)
        min_free = parse_size(archive.min_free)
        if not dry_run:
            with contextlib.suppress(ArchiveError):
                self.target.clean_parts()
        candidates = self._candidates(now, cutoff_day, report)
        # 1. the target keeps keep_days, and max_size with tonight's copies counted in:
        #    not on vacation
        stored = self.target.days()
        if not report.vacation:
            coming = sum(clip_bytes(ds.path, clip) for ds, clip in candidates)
            stored = self._prune_target(stored, cutoff_day, report, coming=coming,
                                        dry_run=dry_run)  # fmt: skip
        space = self.target.space()
        report.target_free = space.free_bytes
        # 2. copy what is new, oldest first
        throttle = Throttle(self._rate(now), stop=self.stop)
        free = space.free_bytes
        since_check = 0
        failures = 0
        for index, (ds, clip) in enumerate(candidates):
            moment = self._clock()
            if self.stop.is_set():
                report.stopped = "stopped"
            elif not (ignore_window or report.vacation or self.in_window(moment)):
                report.stopped = f"the window {archive.window} is over"
            if report.stopped is None:
                size = clip_bytes(ds.path, clip)
                if since_check > RECHECK_SPACE_EVERY:
                    free, since_check = self.target.space().free_bytes, 0
                if free - size < min_free:
                    report.stopped = (
                        f"the target has {format_size(free)} free, archive.min_free is "
                        f"{format_size(min_free)}"
                    )
            if report.stopped is not None:
                report.left = len(candidates) - index
                break
            if dry_run:
                report.copied += 1
                report.copied_bytes += size
                continue
            throttle.rate = self._rate(moment)
            try:
                sent = self.copy_clip(ds, clip, throttle)
            except ArchiveError as exc:
                if self.stop.is_set():
                    report.stopped = "stopped"
                    report.left = len(candidates) - index
                    break
                report.failed += 1
                failures += 1
                logger.warning("archive: %s/%s not copied: %s", ds.camera, clip.id, exc)
                if failures >= MAX_FAILURES_IN_A_ROW:
                    report.stopped = f"{failures} failures in a row, the last: {exc}"
                    report.left = len(candidates) - index - 1
                    break
                continue
            failures = 0
            report.copied += 1
            report.copied_bytes += sent
            free -= sent
            since_check += sent
        # 3. this machine keeps keep_local: not on vacation
        if not report.vacation and archive.keep_local != "forever" and not dry_run:
            self._local_retention(now, report)
        # 4. what is there now; the manifest forgets copies whose day folder is gone
        stored = self.target.days()
        report.target_days = len(stored)
        report.target_bytes = sum(day.bytes for day in stored)
        report.oldest_day = min((day.day for day in stored), default=None)
        with contextlib.suppress(ArchiveError):
            report.kept_bytes = sum(day.bytes for day in self.target.kept())
        with contextlib.suppress(ArchiveError):
            report.target_free = self.target.space().free_bytes
        if not dry_run:
            folders = {day.rel for day in stored}
            fingerprint = self.target.fingerprint
            for ds in datasets(self.config):
                manifest.compact(
                    ds.path,
                    lambda c: c.target != fingerprint or c.rel.rsplit("/", 1)[0] in folders,
                )

    def _prune_target(self, stored: list[Any], cutoff_day: str, report: RunReport, *,
                      coming: int = 0, dry_run: bool) -> list[Any]:  # fmt: skip
        keep = []
        for day in sorted(stored, key=lambda d: (d.day, d.camera)):
            if day.day < cutoff_day:
                if not dry_run:
                    self.target.remove(day.rel)
                report.removed_days.append(day.rel)
            else:
                keep.append(day)
        if self.archive.max_size is not None:
            cap = parse_size(self.archive.max_size)
            total = sum(day.bytes for day in keep) + coming
            newest = max((day.day for day in keep), default=None)
            while keep and total > cap and keep[0].day != newest:
                day = keep.pop(0)
                if not dry_run:
                    self.target.remove(day.rel)
                report.removed_days.append(day.rel)
                total -= day.bytes
            if total > cap:
                report.notes.append(
                    f"with tonight's copies the archive holds {format_size(total)}, over "
                    "archive.max_size: only the newest day is left to give"
                )
        return keep

    def _candidates(
        self, now: float, cutoff_day: str, report: RunReport
    ) -> list[tuple[Dataset, StoredClip]]:
        settle = parse_duration(self.archive.settle)
        cutoff = _midnight(cutoff_day)
        found: list[tuple[float, Dataset, StoredClip]] = []
        for ds in datasets(self.config):
            copied = manifest.load(ds.path, target=self.target.fingerprint)
            for clip in stored_clips(ds.path):
                if clip.id in copied or not has_video(clip) or now - clip.started_at < settle:
                    continue
                if not report.vacation and clip.started_at < cutoff:
                    report.too_old += 1
                    continue
                found.append((clip.started_at, ds, clip))
        found.sort(key=lambda item: (item[0], item[1].camera, item[2].id))
        return [(ds, clip) for _at, ds, clip in found]

    def copy_clip(self, ds: Dataset, clip: StoredClip, throttle: Throttle | None) -> int:
        """One clip with its sidecar, key frames and face crops, as one object; recorded in
        the manifest once its SHA-256 matched there. Returns the bytes sent."""
        members = [Member(path, f"{CLIPS_DIR}/{path.name}") for path in clip.files]
        members += [
            Member(ds.path / FRAMES_DIR / clip.id, f"{FRAMES_DIR}/{clip.id}"),
            Member(ds.path / FACES_DIR / clip.id, f"{FACES_DIR}/{clip.id}"),
        ]
        name = f"{clip.id}.tar" + (".age" if self.age else "")
        folder = check_rel(f"{ds.camera}/{_day(clip.started_at)}")
        with packed_stream(members, age=self.age, recipient=self.recipient) as (stream, _packed):
            sent = self.target.send(folder, name, stream, throttle)
        manifest.add(
            ds.path,
            manifest.Copied(
                id=clip.id, rel=sent.rel, bytes=sent.bytes, sha256=sent.sha256,
                at=self._clock(), target=self.target.fingerprint,
            ),
        )  # fmt: skip
        return sent.bytes

    def _local_retention(self, now: float, report: RunReport) -> None:
        keep_s = parse_duration(self.archive.keep_local)
        people = self.config.people
        stores = ServeStores(
            None, self.config.storage.database.expanduser(), people.dir.expanduser(),
            people.identities.dir.expanduser(),
        )  # fmt: skip
        for ds in datasets(self.config):
            try:
                keep = load_protection(ds.path, stores)
            except ProtectionError as exc:
                report.notes.append(f"{ds.camera}: nothing deleted here: {exc}")
                continue
            copied = manifest.load(ds.path, target=self.target.fingerprint)
            for clip in stored_clips(ds.path):
                if now - clip.started_at <= keep_s:
                    break  # oldest first: the rest is younger
                if clip.id not in copied or keep.reason(clip, NEAR_SPAN_S) is not None:
                    continue
                size = clip_bytes(ds.path, clip)
                try:
                    delete_clip(ds.path, clip, whole=True)
                except OSError as exc:
                    report.notes.append(f"{ds.camera}/{clip.id} not deleted: {exc}")
                    continue
                report.local_deleted += 1
                report.local_freed += size

    # --- imports kept until deleted by hand ---------------------------------------------

    def put(
        self,
        path: Path,
        name: str,
        *,
        part_size: int,
        identity: Path | None,
        delete: bool,
        say: Callable[[str], None] = print,
    ) -> list[dict[str, Any]]:
        """Copy a folder into `kept/<name>/` in parts of about `part_size` (never pruned by
        keep_days), read every part back and compare each file's SHA-256 with the original;
        with `delete`, the folder is deleted here only when every part matched."""
        check_rel(f"{KEPT_DIR}/{name}")
        root = path.expanduser().resolve()
        files = sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())
        if not files:
            raise ArchiveError(f"{root} holds no files")
        if delete and self.age is not None and identity is None:
            raise ArchiveError(
                "deleting after the copy needs the private key to read the copy back "
                "(archive.identity_file or --identity)"
            )
        groups: list[list[Path]] = [[]]
        size = 0
        for file in files:
            length = file.stat().st_size
            if groups[-1] and size + length > part_size:
                groups.append([])
                size = 0
            groups[-1].append(file)
            size += length
        folder = f"{KEPT_DIR}/{name}"
        throttle = Throttle(float(parse_size(self.archive.bandwidth)))
        parts: list[dict[str, Any]] = []
        for number, group in enumerate(groups, 1):
            members = [Member(f, f"{root.name}/{f.relative_to(root).as_posix()}") for f in group]
            part = f"part-{number:04d}.tar" + (".age" if self.age else "")
            with packed_stream(members, age=self.age, recipient=self.recipient) as (stream, packed):
                sent = self.target.send(folder, part, stream, throttle)
            parts.append({"rel": sent.rel, "bytes": sent.bytes, "sha256": sent.sha256,
                          "files": packed.hashes})  # fmt: skip
            say(f"  {sent.rel}: {len(group)} file(s), {format_size(sent.bytes)}, sha256 matched")
        for part_info in parts:
            self.verify(part_info["rel"], part_info["sha256"], part_info["files"],
                        identity=identity)  # fmt: skip
            say(f"  {part_info['rel']}: read back, every file's sha256 matched")
        log_path = state_dir(self.config) / KEPT_LOG
        try:
            log = json.loads(log_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log = {}
        log[name] = {"source": str(root), "at": self._clock(), "target": self.target.label,
                     "parts": [{k: v for k, v in p.items() if k != "files"} | {
                         "files": len(p["files"])} for p in parts]}  # fmt: skip
        write_private(log_path, (json.dumps(log, indent=2) + "\n").encode())
        if delete:
            import shutil

            shutil.rmtree(root)
            say(f"  deleted {root}")
        return parts

    def verify(
        self, rel: str, sha256: str, files: dict[str, str], *, identity: Path | None
    ) -> None:
        """Read an object back: its ciphertext SHA-256 and, with the key, every file in it."""
        stream, close = self.target.open(rel)
        try:
            if self.age is not None and identity is None:  # no key: the ciphertext only
                digest = hashlib.sha256()
                while chunk := stream.read(CHUNK):
                    digest.update(chunk)
                if digest.hexdigest() != sha256:
                    raise ArchiveError(f"{rel}: what came back is not what was sent")
                return
            got = unpack(stream, Path("."), age=self.age, identity=identity, extract=False)
        finally:
            close()
        if got.cipher_sha256 != sha256:
            raise ArchiveError(f"{rel}: what came back is not what was sent")
        if got.hashes != files:
            missing = sorted(set(files) ^ set(got.hashes))[:3]
            raise ArchiveError(f"{rel}: the files inside differ (e.g. {missing})")

    def restore(self, rel_dir: str, dest: Path, *, identity: Path | None,
                only: str | None = None) -> int:  # fmt: skip
        """Every object of `rel_dir` (or the one named `only`) into `dest`."""
        names = self.target.names(check_rel(rel_dir))
        if only is not None:
            names = [n for n in names if n.split(".", 1)[0] == only]
        dest.mkdir(parents=True, exist_ok=True)
        count = 0
        for name in names:
            stream, close = self.target.open(f"{rel_dir}/{name}")
            try:
                unpack(stream, dest, age=self.age if name.endswith(".age") else None,
                       identity=identity)  # fmt: skip
            finally:
                close()
            count += 1
        return count


def next_night(config: ArchiveConfig, now: float) -> float:
    """When the next window starts (now, if it is open)."""
    local = datetime.fromtimestamp(now)
    start, _end = window_minutes(config.window, "archive.window")
    minute = local.hour * 60 + local.minute
    if in_window(window_minutes(config.window, "archive.window"), minute):
        return now
    ahead = (start - minute) % 1440
    return (local.replace(second=0, microsecond=0) + timedelta(minutes=ahead)).timestamp()
