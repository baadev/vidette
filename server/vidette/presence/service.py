"""The presence watch as `vidette serve` runs it (ADR-0051, docs/presence.md).

    a clip with a person (the pre-filter saw one) on a watched camera
        └─▶ a watch: the picture there before the clip (what was already there), then a
            look at the ring every `every` at the place the person was last seen
              ├─ still there ── presence.json: the collector keeps the ring as clips
              └─ gone `empty_looks` times in a row, or `max_watch` ── the watch ends
    a kept clip of the stay arrives (a clip folder's, "presence watch: …")
        └─ judging: the stay has lasted `judge_after`, the person was there during it,
           no clip of it judged within `rejudge_every` ── judged like any clip, with a
           line for the judge and frames enlarged on the person; otherwise kept as
           evidence and never judged on its own

One watch per camera at a time: a clip with a person while a stay goes on changes
nothing; while a watch has not found its person yet, a newer clip's person replaces it.
Uses the pre-filter's detector (YOLOX-S), never a model; a look costs one frame decoded
out of the ring and one detection on a part of it. Nothing here can stop serve: a look
that fails counts as one without a picture.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from vidette.collect.clips import load_meta
from vidette.core.config import PresenceConfig, VidetteConfig
from vidette.core.incidents import Incident
from vidette.ffmpeg import MediaToolError, extract_frame
from vidette.presence.keep import PresenceKeep, presence_path, write_keep
from vidette.presence.ring import RingFrame, frame_at, latest_frame
from vidette.presence.watch import (
    Box,
    Watch,
    WatchSettings,
    search_crop,
    to_picture,
)
from vidette.triage.detector import ObjectDetector
from vidette.triage.track import Sighting
from vidette.verdicts.base import FrameSet
from vidette.verdicts.windows import crop_for

logger = logging.getLogger(__name__)

START_WITHIN_S = 120.0  # a clip that ended longer ago than this starts no watch
BEFORE_S = 1.0  # what was already there: the picture this long before the clip began
REMEMBER_S = 3600.0  # a stay is remembered this long after it ended, for its clips
FRAME_SIDE = 640  # the detector's own input size


@dataclass(frozen=True)
class PresenceJudging:
    """A kept clip of a stay that is judged: the line for the judge, where the person
    was (to enlarge them), and what is kept on the event (`intent.presence`)."""

    stay: str
    boxes: list[Box]
    context: str
    record: dict[str, Any]


def watch_settings(presence: PresenceConfig) -> WatchSettings:
    return WatchSettings(
        every_s=presence.seconds("every"),
        empty_looks=presence.empty_looks,
        max_watch_s=presence.seconds("max_watch"),
        judge_after_s=presence.seconds("judge_after"),
        rejudge_every_s=presence.seconds("rejudge_every"),
        min_score=presence.min_score,
        chunk_s=presence.seconds("chunk"),
    )


def duration_text(seconds: float) -> str:
    """ "40 s", "1 min", "12 min" for the judge's line."""
    if seconds < 90:
        return f"{max(0, round(seconds))} s"
    return f"{round(seconds / 60)} min"


def judge_line(watch: Watch, end: float, settings: WatchSettings) -> str:
    """The judge's one line about a stay (English, like every judge prompt)."""
    since = datetime.fromtimestamp(watch.first_seen).strftime("%H:%M:%S")
    stood = duration_text(max(0.0, min(end, watch.last_seen) - watch.first_seen))
    return (
        f"Context: this recording was kept because a person stood still in about one place,"
        f" where a camera that records on motion records nothing; by its end they had"
        f" stood there about {stood} (since {since}; seen at that place on {watch.seen}"
        f" looks {settings.every_s:.0f} s apart). Say what they are doing there: waiting"
        f" at a door, for a ride or a delivery, a neighbour or one of the household, or"
        f" standing watching this house. Judge only what these frames show."
    )


async def presence_frames(
    video: Path, judging: PresenceJudging, out_dir: Path, *, count: int, duration_s: float
) -> FrameSet:
    """`count` frames spread over a kept clip of a stay: frame 1 the whole picture, the
    others enlarged on where the person stood (vidette.verdicts.windows.crop_for), with a
    line for the judge saying so. MediaToolError when none could be extracted."""
    out_dir.mkdir(parents=True, exist_ok=True)
    count = max(1, count)
    span = max(duration_s, 0.5)
    times = [round(span * (n + 0.5) / count, 2) for n in range(count)]
    crop = crop_for(judging.boxes)
    paths: list[Path] = []
    shown: list[float | None] = []
    for number, at in enumerate(times, start=1):
        try:
            path = await extract_frame(
                video, at, out_dir / f"p{number}.jpg",
                crop=crop if crop is not None and number > 1 else None,
            )  # fmt: skip
        except MediaToolError as exc:
            logger.info("presence frame at %.1f s of %s not extracted: %s", at, video.name, exc)
            continue
        paths.append(path)
        shown.append(at)
    if not paths:
        raise MediaToolError(f"no frame of {video.name} could be extracted")
    note = f"These frames are spread over the {span:.0f} s of this recording."
    if crop is not None and len(paths) > 1:
        note += (
            f" Frame 1 is the whole picture; frames 2 to {len(paths)} are enlarged on the person."
        )
    return FrameSet(paths, shown, "person", duration_s, None, note)


@dataclass
class _Camera:
    rings: list[Path]
    watch: Watch | None = None
    task: asyncio.Task[None] | None = None
    past: list[Watch] = field(default_factory=list)  # stays that ended, newest last


class PresenceService:
    def __init__(
        self,
        config: VidetteConfig,
        detector: ObjectDetector | None,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Any] = asyncio.sleep,
        keep_path: Path | None = None,
    ) -> None:
        self.config = config
        self.detector = detector
        self._clock = clock
        self._sleep = sleep
        settings = config.presence
        self.settings = watch_settings(settings)
        self.keep_path = keep_path or presence_path(config.storage.database)
        self._work = config.storage.media_dir / "presence"
        folders = {f.camera: f for f in config.clip_folders}
        self._cameras: dict[str, _Camera] = {}
        for camera, watched in settings.cameras.items():
            folder = folders.get(camera)
            rings = [watched.ring] if watched.ring is not None else []
            if folder is not None and folder.path / "ring" not in rings:
                rings.append(folder.path / "ring")  # the collector's own, without --ring-dir
            self._cameras[camera] = _Camera(rings)
        self._running = False
        self.triggers: int = 0  # watches started
        self.stays: int = 0  # of them, a person found still there

    # --- lifecycle ---------------------------------------------------------------------

    def watches(self, camera: str) -> bool:
        return self.detector is not None and camera in self._cameras

    def problems(self) -> list[str]:
        """Watched cameras whose ring folder is not there (a collector without a ring,
        or a RAM disk not mounted yet): said at start, the watch reads nothing then."""
        return [
            f"presence.cameras.{camera}: no ring at {', '.join(str(r) for r in state.rings)} "
            "(vidette collect --continuous, with --ring-dir as configured); nobody standing "
            "still is watched there until it appears"
            for camera, state in self._cameras.items()
            if not any(ring.is_dir() for ring in state.rings)
        ]

    def start(self) -> None:
        self._running = self.detector is not None and bool(self._cameras)

    async def stop(self) -> None:
        self._running = False
        for state in self._cameras.values():
            task, state.task = state.task, None
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if state.watch is not None:
                self._finish(state, "stopped")

    # --- a clip with a person starts a watch -------------------------------------------

    def seen(self, incident: Incident, sightings: Sequence[Sighting]) -> bool:
        """The pre-filter saw a person in a finished clip (`sightings`: seconds into it,
        boxes of the upright picture). Starts a watch on its camera unless a stay is
        already being watched there; returns whether one started."""
        state = self._cameras.get(incident.camera)
        if not self._running or state is None or not sightings or incident.partial:
            return False
        ended = incident.ended_at or incident.started_at
        now = self._clock()
        if now - ended > START_WITHIN_S:
            return False
        current = state.watch
        if current is not None and current.established:
            return False  # a stay goes on: this clip's person changes nothing
        last_t = max(s.t for s in sightings)
        last = max((s for s in sightings if s.t == last_t), key=lambda s: s.score)
        rotation, size = _picture(incident)
        watch = Watch(
            camera=incident.camera, anchor=last.box,
            first_seen=incident.started_at + min(s.t for s in sightings),
            last_seen=incident.started_at + last_t, started=now, since=ended,
            rotation=rotation, size=size,
        )  # fmt: skip
        if state.task is not None:
            state.task.cancel()  # its person was never found again: this one instead
        state.watch = watch
        state.task = asyncio.create_task(
            self._run(state, watch, before=incident.started_at - BEFORE_S),
            name=f"presence-{incident.camera}",
        )
        self.triggers += 1
        return True

    # --- the looks -----------------------------------------------------------------------

    async def _run(self, state: _Camera, watch: Watch, *, before: float) -> None:
        settings = self.settings
        try:
            watch.already = await self._already(state, watch, before)
            while watch.ended is None:
                frame, people = await self._look(state, watch)
                at = frame.at if frame is not None else self._clock()
                outcome = watch.look(at, people, settings)
                if outcome == "seen" and watch.seen == 1:
                    self.stays += 1
                    logger.info(
                        "presence %s: a person is still at the place they stopped "
                        "(%.0f s after the clip); the collector keeps the ring from %s",
                        watch.stay, at - watch.since,
                        datetime.fromtimestamp(watch.since).strftime("%H:%M:%S"),
                    )  # fmt: skip
                if watch.established:
                    self._keep(watch)
                if watch.ended is None:
                    await self._sleep(settings.every_s)
        except asyncio.CancelledError:
            raise
        except Exception:  # a watch never takes serve down
            logger.exception("presence watch on %s failed", watch.camera)
            watch.end("stopped", self._clock())
        self._finish(state, watch.ended or "stopped", watch)

    def _finish(self, state: _Camera, why: str, watch: Watch | None = None) -> None:
        watch = watch or state.watch
        if watch is None:
            return
        if watch.ended is None:
            watch.end("stopped", self._clock())
        if watch.established:
            self._keep(watch)
            logger.info(
                "presence %s ended (%s): a person stood %s, %d of %d looks found them",
                watch.stay, why, duration_text(watch.stay_s), watch.seen, watch.looks,
            )  # fmt: skip
            state.past.append(watch)
        now = self._clock()
        state.past = [w for w in state.past if now - (w.ended_at or now) < REMEMBER_S][-8:]
        if state.watch is watch:
            state.watch = None
            state.task = None

    def _keep(self, watch: Watch) -> None:
        now = self._clock()
        try:
            write_keep(
                self.keep_path,
                PresenceKeep(
                    watch.camera, watch.stay, watch.since, watch.keep_until(now, self.settings),
                    self.settings.chunk_s,
                ),
                now=now,
            )  # fmt: skip
        except OSError as exc:
            logger.warning("presence %s: the collector cannot be told to keep it: %s",
                           watch.stay, exc)  # fmt: skip

    async def _already(self, state: _Camera, watch: Watch, at: float) -> list[Box]:
        """Person-like shapes at the place before the person came (a post, a statue):
        never taken for them. Empty when the ring no longer holds that moment."""
        crop = search_crop(watch.anchor, *watch.size)
        out = self._work / watch.camera / "before.jpg"
        frame = await frame_at(state.rings, at, out, rotation=watch.rotation, crop=crop,
                               max_side=FRAME_SIDE)  # fmt: skip
        if frame is None:
            return []
        weak = self.config.understanding.triage.possible_person
        found = [box for score, box in await self._detect(frame.path, crop) if score >= weak]
        if found:
            logger.info("presence %s: %d person-like shape(s) at the place before the clip "
                        "are not taken for the person", watch.stay, len(found))  # fmt: skip
        return found

    async def _look(
        self, state: _Camera, watch: Watch
    ) -> tuple[RingFrame | None, list[tuple[float, Box]] | None]:
        crop = search_crop(watch.anchor, *watch.size)
        out = self._work / watch.camera / "look.jpg"
        frame = await latest_frame(state.rings, out, now=self._clock(), rotation=watch.rotation,
                                   crop=crop, max_side=FRAME_SIDE)  # fmt: skip
        if frame is None:
            return None, None
        return frame, await self._detect(frame.path, crop)

    async def _detect(self, path: Path, crop: Box) -> list[tuple[float, Box]]:
        detector = self.detector
        if detector is None:
            return []
        try:
            image = await asyncio.to_thread(path.read_bytes)
            found = await asyncio.to_thread(detector.detect, image)
        except OSError:
            return []
        return [(d.score, to_picture(crop, d.box)) for d in found if d.kind == "person"]

    # --- the kept clips -----------------------------------------------------------------

    def stay_of(self, camera: str, start: float, end: float) -> Watch | None:
        """The stay a kept clip of `camera` from `start` to `end` belongs to."""
        state = self._cameras.get(camera)
        if state is None:
            return None
        stays = [*state.past, *([state.watch] if state.watch is not None else [])]
        for watch in reversed(stays):
            until = watch.keep_until(self._clock(), self.settings)
            if watch.established and watch.since - 1.0 <= start and end <= until + 2.0:
                return watch
        return None

    def judging(self, incident: Incident) -> PresenceJudging | None:
        """For a kept clip of a stay: the judging, when this clip is the one judged
        (`Watch.wants_judge`); None when it is evidence only (or belongs to no stay this
        serve knows, after a restart)."""
        end = incident.ended_at or incident.started_at
        watch = self.stay_of(incident.camera, incident.started_at, end)
        if watch is None or not watch.wants_judge(incident.started_at, end, self.settings):
            return None
        watch.judged.append(end)
        minutes = watch.minutes(end)
        record = {
            "stay": watch.stay,
            "since": round(watch.first_seen, 2),
            "last_seen": round(watch.last_seen, 2),
            "minutes": round(minutes, 1),
            "looks": watch.looks,
            "seen": watch.seen,
            "every_s": self.settings.every_s,
            "judged": len(watch.judged),
        }
        logger.info("presence %s: the clip to %s is judged (a person has stood %s)",
                    watch.stay, datetime.fromtimestamp(end).strftime("%H:%M:%S"),
                    duration_text(minutes * 60))  # fmt: skip
        return PresenceJudging(
            watch.stay, watch.boxes(incident.started_at, end),
            judge_line(watch, end, self.settings), record,
        )  # fmt: skip

    def evidence(self, incident: Incident) -> dict[str, Any] | None:
        """What is kept on a stay's clip that is not judged: which stay, since when."""
        end = incident.ended_at or incident.started_at
        watch = self.stay_of(incident.camera, incident.started_at, end)
        if watch is None:
            return None
        return {"stay": watch.stay, "since": round(watch.first_seen, 2),
                "minutes": round(watch.minutes(end), 1)}  # fmt: skip


def _picture(incident: Incident) -> tuple[int, tuple[int, int]]:
    """The camera's rotation and the upright picture's size, from the clip's sidecar."""
    video = next((Path(m) for m in incident.media if Path(m).suffix == ".mp4"), None)
    meta = load_meta(video.with_suffix(".json")) if video is not None else None
    if meta is None or not meta.width or not meta.height:
        return 0, (16, 9)
    width, height = meta.width, meta.height
    if meta.rotation in (90, 270):
        width, height = height, width
    return meta.rotation, (width, height)
