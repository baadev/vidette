"""Turning a partial recording into a dataset clip: MP4, key frames, JSON sidecar.

Layout inside the dataset folder (the `vidette eval` format, docs/eval.md):

    clips/20261114-210304.mp4      the wake period or motion, stream-copied (no re-encode)
    clips/20261114-210304.json     ClipMeta: when, how long, codec, why it stopped
    frames/20261114-210304/1.jpg   4 to 8 key frames spread over the clip (≤ 1280 px)
    .partial/<epoch>.mkv.part      a recording in progress (or left by a crash); a clip
                                   cut from a ring on its own disk (`--ring-dir`) is cut
                                   next to that ring instead and only its MP4 lands here
    .early/20261114-210304.mp4     with --early: the first seconds while it still records,
    .early/20261114-210304.json    EarlyMeta; the clip that follows gets the same id

With `--rotate`, the key frames are turned upright and the MP4 carries the rotation as
display metadata (players show it upright, the pixels are untouched).

The id is the local wall-clock time the media started, so it sorts, names the moment and
is a valid dataset entry id. Neither the file names nor the sidecar contain anything about
the camera's address or credentials.
"""

from __future__ import annotations

import json
import logging
import math
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from vidette import __version__
from vidette.ffmpeg import (
    LEAD_S,
    MediaToolError,
    cut_head,
    extract_frames,
    first_packet_s,
    frame_times,
    picture_only,
    probe,
    remux_mp4,
    video_lead,
)
from vidette.streamhealth import measure_file

logger = logging.getLogger(__name__)

CLIPS_DIR = "clips"
FRAMES_DIR = "frames"
PARTIAL_DIR = ".partial"
EARLY_DIR = ".early"
# The stop reason of a stretch kept only because incident mode was on (nothing moved)
INCIDENT_STRETCH = "incident mode: everything is kept"
EARLY_KEEP_S = 3600.0  # early windows are pruned after an hour: the clip supersedes them
PART_SUFFIX = ".mkv.part"
MIN_FRAMES, MAX_FRAMES = 4, 8


class MotionInfo(BaseModel):
    """What the motion gate saw (continuous mode only)."""

    active_s: float  # time covered by frames with motion
    peak_area: float  # largest changed share of the unmasked frame, 0..1
    capped: bool = False  # motion went on past --max; the clip is its first --max
    preroll_s: float
    postroll_s: float


class ClipMeta(BaseModel):
    """The sidecar next to every collected clip."""

    version: Literal[1] = 1
    id: str
    camera: str
    clip: str  # relative to the dataset root
    frames: list[str] = Field(default_factory=list)
    frame_times_s: list[float] = Field(default_factory=list)
    started_at: datetime  # local time with offset
    ended_at: datetime
    duration_s: float
    codec: str | None = None
    width: int | None = None  # as the camera sends it, before `rotation`
    height: int | None = None
    fps: float | None = None
    size_bytes: int = 0
    stop_reason: str
    source: Literal["rtsp"] = "rtsp"
    trigger: Literal["wake", "motion"] = "wake"  # camera woke up / continuous motion gate
    rotation: int = 0  # clockwise degrees applied to the key frames and the MP4's display
    motion: MotionInfo | None = None
    collector: str = f"vidette collect {__version__}"
    adopted: bool = False  # finalized from a partial file left by an interrupted run
    # The face check, added later (docs/people.md). Plain data here: a report this version
    # cannot read must never make the clip itself unreadable.
    people: dict[str, Any] | None = None
    # How the video arrived (vidette.streamhealth): pauses, bursts. Plain data, as above.
    health: dict[str, Any] | None = None
    # When each stage happened (epoch seconds): requested (the session was opened: the
    # camera woke) or motion (the gate opened), first_frame, early (the early window was
    # written), closed (this sidecar). Where an alert's latency goes (docs/telegram.md).
    timeline: dict[str, float] = Field(default_factory=dict)


class EarlyMeta(BaseModel):
    """The sidecar of an early window: the first seconds of a recording still in
    progress, for an alert that does not wait for the clip (`vidette collect --early`)."""

    version: Literal[1] = 1
    id: str  # the clip that follows has the same id
    camera: str
    clip: str  # the early MP4, relative to the dataset root
    started_at: datetime
    window_s: float
    rotation: int = 0
    timeline: dict[str, float] = Field(default_factory=dict)


def frame_count(duration_s: float) -> int:
    """4 frames for short clips, one more per 8 s, at most 8."""
    return max(MIN_FRAMES, min(MAX_FRAMES, math.ceil(duration_s / 8) + 2))


def clip_id(started_at: float) -> str:
    return datetime.fromtimestamp(started_at).strftime("%Y%m%d-%H%M%S")


def _free_id(dataset: Path, base: str) -> str:
    candidate, n = base, 2
    while any((dataset / CLIPS_DIR / f"{candidate}{ext}").exists() for ext in (".mp4", ".mkv")):
        candidate, n = f"{base}-{n}", n + 1
    return candidate


def reserve_id(dataset: Path, started_at: float) -> str:
    """The id a recording that started at `started_at` will have (free in clips/ and in
    .early/), decided early so the early window and the clip share it."""
    base = clip_id(started_at)
    candidate, n = base, 2
    while (dataset / EARLY_DIR / f"{candidate}.json").exists() or any(
        (dataset / CLIPS_DIR / f"{candidate}{ext}").exists() for ext in (".mp4", ".mkv")
    ):
        candidate, n = f"{base}-{n}", n + 1
    return candidate


async def write_early(
    part: Path,
    dataset: Path,
    *,
    entry_id: str,
    camera: str,
    started_at: float,
    window_s: float,
    rotation: int = 0,
    timeline: dict[str, float] | None = None,
) -> EarlyMeta | None:
    """The first `window_s` of a recording in progress as `.early/<id>.mp4` and its
    sidecar (written last, atomically: a reader that sees the sidecar sees the MP4).
    None when it cannot be cut; the recording itself is never touched."""
    early = dataset / EARLY_DIR
    early.mkdir(parents=True, exist_ok=True)
    _prune_early(early)
    video = early / f"{entry_id}.mp4"
    source, picture = part, early / f"{entry_id}.picture.mkv"
    try:
        info = await probe(part)
        # a waking camera's sound can come before its picture: the window starts at the
        # picture (ADR-0049), or there is nothing to look at in it
        lead = await video_lead(part)
        lead = lead if lead > LEAD_S else 0.0
        if lead:
            await picture_only(part, picture)
            source = picture
        await cut_head(
            source, video, window_s, hevc=info.codec in ("hevc", "h265"), rotation=rotation
        )
        # a window with a video track but no frame in it (cut out of a stream whose
        # picture is stamped far from its sound, ADR-0050) is no window: nothing in it
        # can be checked, and the clip follows anyway
        if await first_packet_s(video, "v:0") is None:
            video.unlink(missing_ok=True)
            raise MediaToolError("no picture in its first seconds")
    except MediaToolError as exc:
        logger.warning("no early window for %s: %s", entry_id, exc)
        return None
    finally:
        picture.unlink(missing_ok=True)
    started_at += lead
    stages = {**(timeline or {}), "early": time.time()}
    meta = EarlyMeta(
        id=entry_id,
        camera=camera,
        clip=video.relative_to(dataset).as_posix(),
        started_at=datetime.fromtimestamp(started_at).astimezone(),
        window_s=window_s,
        rotation=rotation,
        timeline={key: round(value, 3) for key, value in stages.items()},
    )
    _write_json(early / f"{entry_id}.json", meta.model_dump_json(indent=2) + "\n")
    return meta


def _prune_early(early: Path) -> None:
    cutoff = time.time() - EARLY_KEEP_S
    for path in early.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def load_early(path: Path) -> EarlyMeta | None:
    try:
        return EarlyMeta.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def partial_path(dataset: Path, started: float) -> Path:
    return dataset / PARTIAL_DIR / f"{int(started * 1000)}{PART_SUFFIX}"


def _write_json(path: Path, data: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


async def finalize(
    part: Path,
    dataset: Path,
    *,
    camera: str,
    started_at: float,
    stop_reason: str,
    min_seconds: float,
    adopted: bool = False,
    rotation: int = 0,
    ended_at: float | None = None,
    trigger: Literal["wake", "motion"] = "wake",
    motion: MotionInfo | None = None,
    entry_id: str | None = None,
    timeline: dict[str, float] | None = None,
) -> ClipMeta | None:
    """Promote `part` to a clip; None (and the part deleted) when it is too short or
    unreadable. Never raises for a bad recording: it is logged and dropped.

    `ended_at` anchors the clip at its end instead (a cut out of the ring starts on the
    key frame before the requested start, so the end is the precise side)."""
    try:
        info = await probe(part)
    except MediaToolError as exc:
        logger.warning("dropping an unreadable recording (%s)", exc)
        part.unlink(missing_ok=True)
        return None
    # sound before the first picture (a waking camera, ADR-0049): the clip keeps its
    # picture alone, from its first frame, and its times are the picture's; if that
    # fails, the recording is kept as it is
    try:
        lead = await video_lead(part) if info.codec is not None else 0.0
        if lead > LEAD_S:
            trimmed = part.with_name(part.name + ".picture.mkv")
            await picture_only(part, trimmed)
            trimmed.replace(part)
            info = await probe(part)
            if ended_at is None:
                started_at += lead
            logger.info("%.1f s of sound before the first picture: the clip keeps the "
                        "picture alone", lead)  # fmt: skip
    except MediaToolError as exc:
        logger.warning("kept with the sound before its first picture: %s", exc)
    if info.duration_s < min_seconds or info.codec is None:
        logger.info(
            "dropping a %.1f s recording (shorter than --min %.0f s)", info.duration_s, min_seconds
        )
        part.unlink(missing_ok=True)
        return None

    if ended_at is not None:
        started_at = ended_at - info.duration_s
    if entry_id is None or any(
        (dataset / CLIPS_DIR / f"{entry_id}{ext}").exists() for ext in (".mp4", ".mkv")
    ):
        entry_id = _free_id(dataset, clip_id(started_at))
    clips = dataset / CLIPS_DIR
    clips.mkdir(parents=True, exist_ok=True)
    clip = clips / f"{entry_id}.mp4"
    try:
        tagged = await remux_mp4(part, clip, hevc=info.codec in ("hevc", "h265"),
                                 rotation=rotation)
        if not tagged:
            logger.warning("this ffmpeg cannot tag %s with its rotation (needs 6.0 or newer); "
                           "the key frames are turned anyway", clip.name)
    except MediaToolError as exc:
        # Some camera codecs do not fit MP4; Matroska is a valid dataset format too.
        clip = clips / f"{entry_id}.mkv"
        logger.warning("keeping %s as Matroska: %s", clip.name, exc)
        shutil.move(part, clip)  # the part may be on another disk (a RAM disk ring)
    part.unlink(missing_ok=True)

    times = frame_times(info.duration_s, frame_count(info.duration_s))
    frames: list[Path] = []
    try:
        extracted = await extract_frames(
            clip, times, dataset / FRAMES_DIR / entry_id, rotation=rotation
        )
        frames = [frame.path for frame in extracted]
        times = [frame.at_s for frame in extracted]  # a frame lost on the way: the one before
    except MediaToolError as exc:
        logger.warning("key frames for %s incomplete: %s", entry_id, exc)
        frames = sorted((dataset / FRAMES_DIR / entry_id).glob("*.jpg"))

    health: dict[str, Any] | None = None
    try:
        measured = await measure_file(clip, info.fps)
        health = measured.model_dump(mode="json")
    except MediaToolError as exc:
        logger.warning("stream health for %s not measured: %s", entry_id, exc)

    started = datetime.fromtimestamp(started_at).astimezone()
    meta = ClipMeta(
        id=entry_id,
        camera=camera,
        clip=clip.relative_to(dataset).as_posix(),
        frames=[frame.relative_to(dataset).as_posix() for frame in frames],
        frame_times_s=times[: len(frames)],
        started_at=started,
        ended_at=datetime.fromtimestamp(started_at + info.duration_s).astimezone(),
        duration_s=round(info.duration_s, 2),
        codec=info.codec,
        width=info.width,
        height=info.height,
        fps=info.fps,
        size_bytes=clip.stat().st_size,
        stop_reason=stop_reason,
        trigger=trigger,
        rotation=rotation,
        motion=motion,
        adopted=adopted,
        health=health,
        timeline={
            key: round(value, 3)
            for key, value in {
                **(timeline or {}),
                "first_frame": started_at,
                "closed": time.time(),
            }.items()
        },
    )
    _write_json(clips / f"{entry_id}.json", meta.model_dump_json(indent=2) + "\n")
    return meta


async def adopt_leftovers(
    dataset: Path,
    *,
    camera: str,
    min_seconds: float,
    rotation: int = 0,
    trigger: Literal["wake", "motion"] = "wake",
    scratch: Path | None = None,
) -> list[ClipMeta]:
    """Finalize partial recordings an interrupted run left behind (crash, kill, reboot),
    in the dataset's `.partial/` and in `scratch` (where clips cut from a ring on its own
    disk are cut first)."""
    adopted: list[ClipMeta] = []
    folders = [dataset / PARTIAL_DIR, *([scratch] if scratch is not None else [])]
    parts = [part for folder in folders for part in sorted(folder.glob(f"*{PART_SUFFIX}"))]
    for part in parts:
        stem = part.name.removesuffix(PART_SUFFIX)
        started = int(stem) / 1000 if stem.isdigit() else part.stat().st_mtime
        meta = await finalize(
            part,
            dataset,
            camera=camera,
            started_at=started,
            stop_reason="adopted after an interrupted run",
            min_seconds=min_seconds,
            adopted=True,
            rotation=rotation,
            trigger=trigger,
        )
        if meta is not None:
            adopted.append(meta)
    return adopted


def load_meta(path: Path) -> ClipMeta | None:
    try:
        return ClipMeta.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
