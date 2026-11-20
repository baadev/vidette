"""How every camera is doing, in facts a person can act on.

One report per camera, whoever records it: a camera added from the web app (Vidette runs
its recorder), a clip folder from the config, or a camera that only shows up in events
(Frigate). The report is facts plus `problems`: short codes with numbers, which the web
app turns into one plain sentence and one thing to do (web/src/i18n.ts). No sentence is
written here, so the server stays language-free.

Cheap by construction: a folder's facts come from its newest sidecars and a size walk
that is cached for a minute; reachability is one TCP connect, cached for 30 s; the
judge's latency is the median of the camera's last verdicts.
"""

from __future__ import annotations

import asyncio
import shutil
import statistics
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from vidette.clipfolder import find_clips, stamp_from_name
from vidette.collect.clips import load_meta
from vidette.collect.disk import dir_size
from vidette.collect.ring import RING_DIR
from vidette.db import EventRow

State = Literal["online", "offline", "asleep", "starting", "paused", "quiet", "unknown"]
Severity = Literal["error", "warning", "info"]

DAY_S = 86400.0
QUIET_AFTER_S = 24 * 3600.0  # no clip this long on a camera that had some: worth a look
STARTING_FOR_S = 45.0
LOW_FPS = 8.0
SLOW_JUDGE_S = 90.0
DISK_NEARLY_FULL = 0.97
FOLDER_CACHE_S = 60.0
REACH_CACHE_S = 30.0
JUDGED_SAMPLE = 30


class Problem(BaseModel):
    code: str  # web/src/i18n.ts: health.problem.<code>
    severity: Severity
    params: dict[str, Any] = Field(default_factory=dict)


class CameraHealth(BaseModel):
    id: str
    name: str
    managed: bool  # added from the web app: Vidette runs its recorder
    source: Literal["app", "folder", "frigate"]
    enabled: bool = True
    state: State = "unknown"
    host: str | None = None
    vendor: str | None = None
    mode: str | None = None
    rotate: int = 0
    last_clip_at: float | None = None
    clips_24h: int | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    codec: str | None = None
    disk_bytes: int | None = None
    disk_cap_bytes: int | None = None
    judge_latency_s: float | None = None  # median model time of its last verdicts
    judged: int = 0  # how many verdicts that median is from
    alerts_24h: int = 0
    recorder_restarts: int = 0
    recorder_since: float | None = None
    snapshot: str | None = None  # URL of its newest key frame
    problems: list[Problem] = Field(default_factory=list)


class DiskOut(BaseModel):
    path: str
    free_bytes: int
    total_bytes: int
    min_free_bytes: int


@dataclass
class FolderFacts:
    exists: bool = False
    last_clip_at: float | None = None
    clips_24h: int = 0
    clips_total: int = 0
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    codec: str | None = None
    rotation: int = 0
    disk_bytes: int = 0
    stalled_share: float | None = None  # of the last clips, how many arrived with pauses
    frame: Path | None = None  # newest key frame


def folder_facts(root: Path, *, now: float) -> FolderFacts:
    """Blocking (run in a thread): what a clip folder says about its camera."""
    if not root.is_dir():
        return FolderFacts()
    facts = FolderFacts(exists=True)
    clips = sorted(find_clips(root), key=lambda p: p.name)
    facts.clips_total = len(clips)
    for clip in clips:
        at = stamp_from_name(clip.stem)
        if at is not None and now - at <= DAY_S:
            facts.clips_24h += 1
    stalled, measured = 0, 0
    for clip in reversed(clips[-12:]):
        meta = load_meta(clip.with_suffix(".json"))
        if meta is None:
            if facts.last_clip_at is None:
                try:
                    facts.last_clip_at = clip.stat().st_mtime
                except OSError:
                    continue
            continue
        if facts.last_clip_at is None:
            facts.last_clip_at = meta.ended_at.timestamp()
        if facts.width is None and meta.width:
            facts.width, facts.height = meta.width, meta.height
            facts.fps, facts.codec, facts.rotation = meta.fps, meta.codec, meta.rotation
        if facts.frame is None:
            for frame in reversed(meta.frames):
                if (root / frame).is_file():
                    facts.frame = root / frame
                    break
        if meta.health is not None:
            measured += 1
            longest = float(meta.health.get("longest_stall_s") or 0.0)
            span = float(meta.health.get("span_s") or 0.0)
            missing = float(meta.health.get("missing_s") or 0.0)
            if longest >= 2.0 or (span > 0 and missing / span >= 0.10):
                stalled += 1
    if measured >= 4:
        facts.stalled_share = stalled / measured
    facts.disk_bytes = dir_size(root, skip=(RING_DIR,))  # the lookback ring has its own cap
    return facts


def judge_facts(rows: list[EventRow], *, now: float) -> tuple[float | None, int, int]:
    """(median model seconds, verdicts it is from, alerts in the last day)."""
    latencies: list[float] = []
    alerts = 0
    for row in rows:
        verdicts = (row.intent or {}).get("verdicts") or []
        total = 0.0
        for verdict in verdicts:
            if isinstance(verdict, dict) and isinstance(verdict.get("latency_s"), int | float):
                total += float(verdict["latency_s"])
        if total > 0:
            latencies.append(total)
        if row.state == "confirmed" and now - row.started_at <= DAY_S:
            alerts += 1
    if not latencies:
        return None, 0, alerts
    return round(statistics.median(latencies), 1), len(latencies), alerts


@dataclass
class _Cached:
    at: float
    value: Any


@dataclass
class HealthProbe:
    """The slow looks, cached: folder walks and reachability checks."""

    reach: Callable[[str, int], Awaitable[bool]]
    clock: Callable[[], float] = time.time
    _folders: dict[str, _Cached] = field(default_factory=dict)
    _reach: dict[tuple[str, int], _Cached] = field(default_factory=dict)

    async def folder(self, root: Path) -> FolderFacts:
        key = str(root)
        cached = self._folders.get(key)
        now = self.clock()
        if cached is not None and now - cached.at < FOLDER_CACHE_S:
            return cached.value  # type: ignore[no-any-return]
        facts = await asyncio.to_thread(folder_facts, root, now=now)
        self._folders[key] = _Cached(now, facts)
        return facts

    async def reachable(self, host: str, port: int) -> bool:
        cached = self._reach.get((host, port))
        now = self.clock()
        if cached is not None and now - cached.at < REACH_CACHE_S:
            return bool(cached.value)
        answer = await self.reach(host, port)
        self._reach[(host, port)] = _Cached(now, answer)
        return answer

    def forget(self, root: Path) -> None:
        self._folders.pop(str(root), None)


def disk_of(path: Path, min_free_bytes: int) -> DiskOut | None:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return None
    return DiskOut(
        path=str(path),
        free_bytes=usage.free,
        total_bytes=usage.total,
        min_free_bytes=min_free_bytes,
    )


def folder_problems(
    health: CameraHealth, facts: FolderFacts, *, now: float, judge_on: bool
) -> list[Problem]:
    """Problems any recorded camera can have, from its folder and its verdicts."""
    problems: list[Problem] = []
    if not facts.exists and not health.managed:
        problems.append(Problem(code="folder_missing", severity="error"))
        return problems
    if (
        health.enabled
        and health.state not in ("offline", "starting", "asleep")
        and facts.last_clip_at is not None
        and now - facts.last_clip_at > QUIET_AFTER_S
    ):
        hours = int((now - facts.last_clip_at) // 3600)
        problems.append(Problem(code="no_clips", severity="warning", params={"hours": hours}))
    if facts.fps is not None and facts.fps < LOW_FPS:
        problems.append(Problem(code="low_fps", severity="warning", params={"fps": facts.fps}))
    if facts.stalled_share is not None and facts.stalled_share >= 0.5:
        problems.append(
            Problem(
                code="stalls",
                severity="warning",
                params={"percent": round(facts.stalled_share * 100)},
            )
        )
    if (
        health.disk_cap_bytes
        and facts.disk_bytes >= health.disk_cap_bytes * DISK_NEARLY_FULL
        and not health.managed  # a managed camera makes room itself
    ):
        problems.append(Problem(code="folder_full", severity="warning"))
    slow = health.judge_latency_s is not None and health.judge_latency_s >= SLOW_JUDGE_S
    if judge_on and slow and health.judged >= 5:
        problems.append(
            Problem(
                code="judge_slow",
                severity="info",
                params={"seconds": round(health.judge_latency_s or 0)},
            )
        )
    return problems
