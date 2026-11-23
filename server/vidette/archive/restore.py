"""Clips back from the archive when someone asks for one (ADR-0040).

A clip with a verified copy may be gone here: the collector's pruner, `keep_local` or an
early run deleted it. When the bot is asked for it (the 🎞 whole-clip button, the other
cameras, a video asked for in plain words), its copy is read back from the archive's
target over the same connection the archive uses, checked against the SHA-256 recorded
when it was sent, decrypted with `archive.identity_file` and unpacked into
`<storage.media_dir>/restored/<camera>/` with the dataset's layout (`clips/`, `frames/`,
`faces/`), so everything that reads a clip folder reads it there. A restored clip stays a
day, then goes like the mosaics. Restored clips are never in a clip folder: nothing judges
them again, and no collector counts them against its cap.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from vidette.archive import manifest
from vidette.archive.engine import datasets
from vidette.archive.pack import find_age, unpack
from vidette.archive.target import ArchiveError, Target, parse_target
from vidette.collect.clips import CLIPS_DIR, FRAMES_DIR
from vidette.collect.prune import FACES_DIR, _stamp
from vidette.core.config import ClipFolderConfig, VidetteConfig
from vidette.eval.dataset import VIDEO_SUFFIXES

RESTORED_DIR = "restored"  # under storage.media_dir
KEEP_S = 86400.0  # a restored clip stays a day
STAMP_SLACK_S = 130.0  # a clip stamped this long before a window may still reach into it


class Restorer:
    """Reads clips back from the archive. Blocking: call it in a thread."""

    def __init__(
        self,
        config: VidetteConfig,
        *,
        target: Target | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._target = target
        self._clock = clock
        self._guard = threading.Lock()
        self._busy: dict[str, threading.Lock] = {}  # one fetch per clip at a time

    @property
    def enabled(self) -> bool:
        archive = self.config.archive
        return archive.enabled and bool(archive.target or self._target is not None)

    def target(self) -> Target:
        if self._target is None:
            archive = self.config.archive
            self._target = parse_target(archive.target or "", archive.ssh_options)
        return self._target

    def root(self, camera: str) -> Path:
        return self.config.storage.media_dir.expanduser() / RESTORED_DIR / camera

    def dataset_of(self, camera: str) -> Path | None:
        return next((ds.path for ds in datasets(self.config) if ds.camera == camera), None)

    def copy_of(self, dataset: Path, clip_id: str) -> manifest.Copied | None:
        """The clip's verified copy on the configured target, if there is one."""
        if not self.enabled:
            return None
        return manifest.load(dataset, target=self.target().fingerprint).get(clip_id)

    def cached(self, camera: str, clip_id: str) -> Path | None:
        for suffix in sorted(VIDEO_SUFFIXES):
            path = self.root(camera) / CLIPS_DIR / f"{clip_id}{suffix}"
            if path.is_file():
                return path
        return None

    def fetch(self, camera: str, clip_id: str, *, dataset: Path | None = None) -> Path:
        """The clip's video, restored (or already restored within the day). Raises
        ArchiveError when it is not in the archive or cannot be read back (the target
        unreachable, a damaged copy, no key)."""
        found = self.cached(camera, clip_id)
        if found is not None:
            return found
        folder = dataset or self.dataset_of(camera)
        copy = self.copy_of(folder, clip_id) if folder is not None else None
        if copy is None:
            raise ArchiveError(f"{camera}/{clip_id} is not in the archive")
        with self._guard:
            lock = self._busy.setdefault(f"{camera}/{clip_id}", threading.Lock())
        with lock:
            found = self.cached(camera, clip_id)
            if found is not None:
                return found
            self.prune()
            self._unpack(camera, clip_id, copy)
        found = self.cached(camera, clip_id)
        if found is None:
            raise ArchiveError(f"the archive's copy of {camera}/{clip_id} holds no video")
        return found

    def _unpack(self, camera: str, clip_id: str, copy: manifest.Copied) -> None:
        archive = self.config.archive
        encrypted = copy.rel.endswith(".age")
        age = find_age(archive.age) if encrypted else None
        identity = archive.identity_file
        if encrypted and identity is None:
            raise ArchiveError("restoring needs the private key: set archive.identity_file")
        root = self.root(camera)
        work = root / f".{clip_id}.part"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, mode=0o700)
        try:
            stream, close = self.target().open(copy.rel)
            try:
                got = unpack(stream, work, age=age, identity=identity)
            finally:
                close()
            if got.cipher_sha256 != copy.sha256:
                raise ArchiveError("what came back from the archive is not what was sent")
            for sub in (CLIPS_DIR, FRAMES_DIR, FACES_DIR):
                part = work / sub
                if not part.is_dir():
                    continue
                for item in part.iterdir():
                    place = root / sub / item.name
                    place.parent.mkdir(parents=True, exist_ok=True)
                    if place.is_dir():
                        shutil.rmtree(place)
                    os.replace(item, place)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def archived_between(
        self, folder: ClipFolderConfig, start: float, end: float, *, lag_s: float = 0.0
    ) -> list[str]:
        """Clips of `folder` with a copy in the archive and none in the folder whose stamp
        may show a moment in [start, end], oldest first (restored ones are `cached`)."""
        dataset = folder.path.expanduser()
        if not self.enabled or not dataset.is_dir():
            return []
        copies = manifest.load(dataset, target=self.target().fingerprint)
        found: list[tuple[float, str]] = []
        for clip_id in copies:
            stamp = _stamp(clip_id)
            if stamp is None or not (start - STAMP_SLACK_S <= stamp <= end + lag_s + 60):
                continue
            if any((dataset / CLIPS_DIR / f"{clip_id}{s}").exists() for s in VIDEO_SUFFIXES):
                continue
            found.append((stamp, clip_id))
        return [clip_id for _stamp_at, clip_id in sorted(found)]

    def prune(self) -> int:
        """Restored clips older than a day go (with their key frames and crops)."""
        top = self.config.storage.media_dir.expanduser() / RESTORED_DIR
        cutoff = self._clock() - KEEP_S
        gone = 0
        with contextlib.suppress(OSError):
            for camera in top.iterdir():
                for sub in (CLIPS_DIR, FRAMES_DIR, FACES_DIR):
                    with contextlib.suppress(OSError):
                        for item in (camera / sub).iterdir():
                            try:
                                if item.lstat().st_mtime >= cutoff:
                                    continue
                                if item.is_dir() and not item.is_symlink():
                                    shutil.rmtree(item)
                                else:
                                    item.unlink()
                                gone += 1
                            except OSError:
                                continue
        return gone


def plain_error(exc: BaseException, target: Target | None = None) -> str:
    """An archive error for a chat: without the target's address in front."""
    text = str(exc)
    if target is not None:
        text = text.removeprefix(f"{target.label}: ")
    return text.strip()[:200]
