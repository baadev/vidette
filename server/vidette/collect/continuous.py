"""`vidette collect --continuous`: a camera that streams all the time, a ring, a motion gate.

    camera ──RTSP──▶ ffmpeg ─┬─ copy ───────────────▶ ring/<time>.mkv  (60 s segments)
                             └─ 4 fps, 256×144 grey, |frame − previous| ──▶ motion gate
    motion event + pre-roll and post-roll ──▶ cut from the ring (copy) ──▶ clips/<id>.mp4

One ffmpeg, one RTSP session: the camera (or its base station) may serve one client per
stream, so the recording and the motion analysis share the connection. The ring is a
lookback buffer, not a recording (ADR-0011): it exists so a clip can start a few seconds
before the motion, and it is trimmed to `--ring-size` and `--ring-keep`.

Disk priority, highest first: the free-space floor (`--min-free`), the clips
(`--max-size`), the ring. The ring never grows into the last `CLIP_RESERVE_BYTES` above
the floor; when clips eat into that, the ring gives up its oldest segments; only when
the ring is down to its last few segments and free space is still below the floor does
recording stop (and it resumes by itself when space comes back).

A clip is cut as soon as the ring holds its end: the open segment is written in
half-second Matroska clusters, flushed at once, so it is read while it grows (it used to
wait up to one `--segment` for the segment to finish). Then it is remuxed to MP4 and gets
its key frames and sidecar exactly like a battery-camera clip, so `vidette label` and the
clip-folder source read it unchanged. With `--early`, a motion event that has run
`early_s` also gets its first seconds (with the pre-roll) in .early/ under the id its clip
will have.

The ring may live on a disk of its own (`--ring-dir`, ADR-0035): a RAM disk, so the
stream that passes through the ring all day costs the SSD nothing, and the clips are cut
next to it so only the finished MP4 is written to the dataset. That ring is held to
`--ring-size` and to its disk's free space (several cameras share one RAM disk), and a
ring dir that is missing (the RAM disk is not mounted yet after a restart) is waited for,
then replaced by a ring in the dataset, with a warning, until it appears.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from vidette.collect.clips import (
    CLIPS_DIR,
    FRAMES_DIR,
    PART_SUFFIX,
    PARTIAL_DIR,
    MotionInfo,
    adopt_leftovers,
    finalize,
    partial_path,
    reserve_id,
    write_early,
)
from vidette.collect.collector import (
    INCIDENT_MIN_S,
    Collector,
    CollectSettings,
    CollectStats,
    backoff,
)
from vidette.collect.disk import FRAMES_RESERVE_BYTES, GB, MB, free_bytes, measure
from vidette.collect.motion import (
    STORM_BASELINE_S,
    STORM_SPIKE_EVENT_S,
    STORM_SPIKE_FACTOR,
    STORM_SPIKES_PER_HOUR,
    FrameScorer,
    MotionDetector,
    MotionEvent,
    MotionSettings,
    StormKind,
)
from vidette.collect.ring import (
    RING_DIR,
    Ring,
    Segment,
    cut,
    name_time,
    output_pattern,
    plan_cut,
)
from vidette.collect.session import (
    CLUSTER_MS,
    PROBE_US,
    Outcome,
    ask_to_finish,
    classify,
    timestamp_input,
    wait_or_force,
)
from vidette.collect.target import RtspTarget
from vidette.ffmpeg import MediaToolError, binary
from vidette.presence.keep import PRESENCE_STRETCH
from vidette.units import format_duration, format_size

logger = logging.getLogger(__name__)

CLIP_RESERVE_BYTES = 512 * MB  # the ring leaves this much above the floor for clips
MIN_RING_SEGMENTS = 3
# a stretch from before the alert kept out of the ring (ADR-0048), and how late its first
# frame may be before the clip says the ring no longer held all of it
BEFORE_ALERT = "incident mode: before the alert, from the ring"
INCIDENT_KEPT = "incident mode: everything is kept"
PRESENCE_MIN_S = 1.0  # a stretch kept for a person standing still is at least this long
PARTIAL_SAY_S = 2.0
_TICK_S = 1.0
_STDERR_LINES = 12
_LONG_SESSION_S = 60.0  # a stream that ran this long ended normally; reconnect quickly
_FLOWING_S = 5.0  # analysis frames this recent: the stream is being watched


def default_hwaccel() -> str | None:
    """Hardware decoding for the motion branch: VideoToolbox on a Mac (about 5 % of a
    core for 1080p at 15 fps instead of about 20 %), software elsewhere."""
    return "videotoolbox" if sys.platform == "darwin" else None


@dataclass(frozen=True)
class ContinuousSettings:
    segment_s: float = 60.0
    ring_max_bytes: int = 3 * GB
    ring_max_age_s: float = 24 * 3600.0
    preroll_s: float = 3.0
    postroll_s: float = 3.0
    motion: MotionSettings = field(default_factory=MotionSettings)
    hwaccel: str | None = None
    stall_s: float = 20.0  # no analysis frame for this long: restart the stream
    reconnect_s: tuple[float, float] = (5.0, 300.0)  # after a drop: first wait, cap
    status_every_s: float = 3600.0
    # Ring segments younger than this are never deleted for --ring-size (only for the
    # free-space floor and the clips' reserve): the last half hour can always be cut out
    # again, for an incident nobody saw as one at the time (ADR-0022).
    ring_min_age_s: float = 1800.0
    incident_chunk_s: float = 30.0  # a continuous stream in incident mode: clips this long
    # The ring, and the clips being cut from it, in `<ring_dir>/<camera>/` instead of the
    # dataset: a RAM disk (ADR-0035). There the ring is held to `ring_max_bytes` (no
    # `ring_min_age_s`: the disk is shared) and to `ring_min_free_bytes` free on that disk.
    ring_dir: Path | None = None
    ring_wait_s: float = 30.0  # at start, wait this long for a missing ring_dir
    ring_min_free_bytes: int = 64 * MB
    ring_check_s: float = 60.0  # on the fallback ring, look for ring_dir this often


def continuous_command(
    ffmpeg: str,
    url: str,
    ring: Path,
    *,
    segment_s: float,
    silence_s: float,
    motion: MotionSettings | None,
    hwaccel: str | None,
    wallclock: bool = False,
    sound: bool = True,
) -> list[str]:
    """One input, two outputs: the ring (stream copy) and the motion branch (raw grey
    difference frames on stdout). Without `motion` (a separate detection stream, see
    `detect_command`) only the ring: nothing is decoded. Without `sound` the ring holds
    the picture alone: a base station's camera, whose sound clock drifts from its
    picture's (ADR-0050)."""
    hw = ["-hwaccel", hwaccel] if hwaccel and motion is not None else []
    branch = (
        []
        if motion is None
        else ["-map", "0:v:0", "-vf", motion.filter_graph(),
              "-f", "rawvideo", "-pix_fmt", "gray", "-flush_packets", "1", "pipe:1"]
    )  # fmt: skip
    return [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostats",
        *hw,
        "-rtsp_transport", "tcp",
        "-timeout", str(int(silence_s * 1_000_000)),
        # the camera's sound too, when it sends any (ADR-0046): copied like the picture;
        # not a base station's camera's (ADR-0050)
        "-allowed_media_types", "video+audio" if sound else "video",
        "-analyzeduration", str(PROBE_US), "-probesize", str(PROBE_US),
        *timestamp_input(wallclock),
        "-i", url,
        "-map", "0:v:0", *(["-map", "0:a:0?"] if sound else []), "-c", "copy",
        "-f", "segment", "-segment_time", f"{segment_s:g}", "-segment_format", "matroska",
        # the open segment is readable up to its last half second: early windows and
        # clips are cut from it without waiting for it to finish
        "-segment_format_options", f"flush_packets=1:cluster_time_limit={CLUSTER_MS}",
        "-reset_timestamps", "1", "-strftime", "1", output_pattern(ring),
        *branch,
    ]  # fmt: skip


def detect_command(
    ffmpeg: str, url: str, *, silence_s: float, motion: MotionSettings, hwaccel: str | None
) -> list[str]:
    """The motion branch alone, from another stream of the same camera (its sub-stream,
    `--detect-url-file`): a 640×360 stream costs a fraction of decoding the 4K main one,
    whose recording is then a plain copy. Masks are fractions of the frame, so the same
    `--mask` values hold for both streams of one camera."""
    hw = ["-hwaccel", hwaccel] if hwaccel else []
    return [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostats",
        *hw,
        "-rtsp_transport", "tcp",
        "-timeout", str(int(silence_s * 1_000_000)),
        "-allowed_media_types", "video",
        "-analyzeduration", str(PROBE_US), "-probesize", str(PROBE_US),
        "-i", url,
        "-map", "0:v:0", "-vf", motion.filter_graph(),
        "-f", "rawvideo", "-pix_fmt", "gray", "-flush_packets", "1", "pipe:1",
    ]  # fmt: skip


def event_reason(event: MotionEvent) -> str:
    """Why a motion event's clip is kept (its sidecar's `stop_reason`)."""
    if event.storm is not None:
        return event.storm.value  # "storm spike" / "storm sample"
    return "motion longer than --max" if event.capped else "motion"


def event_note(event: MotionEvent) -> str:
    """The end of a kept clip's log line: how the gate closed it, if not plainly."""
    if event.storm is StormKind.spike:
        capped = f", capped at {STORM_SPIKE_EVENT_S:g} s" if event.capped else ""
        return f" · {StormKind.spike.value}{capped}"
    if event.storm is StormKind.sample:
        return f" · {StormKind.sample.value}"
    return " · capped at --max" if event.capped else ""


def clip_window(
    event: MotionEvent, *, preroll_s: float, postroll_s: float, min_s: float, max_s: float
) -> tuple[float, float]:
    """[start, end] of the clip for one motion event, within --min and --max."""
    start = event.start - preroll_s
    end = event.end + postroll_s
    if end - start < min_s:
        end = start + min_s
    return start, min(end, start + max_s)


def incident_spans(
    cursor: float,
    end: float,
    windows: list[tuple[float, float]],
    *,
    since: float,
    chunk_s: float,
) -> list[tuple[float, float, str]]:
    """The stretches of [cursor, end] no clip covers, in pieces of `chunk_s`, each with
    why it is kept: before the alert's moment `since` it came out of the ring (ADR-0048),
    a stretch across `since` is cut there (pure)."""
    found: list[tuple[float, float, str]] = []
    for low, high in uncovered(cursor, end, windows, min_s=INCIDENT_MIN_S):
        parts = [(low, high)]
        if low < since < high:
            parts = [(low, since), (since, high)]
        for a, b in parts:
            reason = BEFORE_ALERT if b <= since else INCIDENT_KEPT
            found += [(start, stop, reason) for start, stop in chunks(a, b, chunk_s)]
    return found


def held_reason(reason: str, asked: float, first_frame: float) -> str:
    """A clip from before the alert whose ring no longer held its start says from when
    it did (pure)."""
    if reason != BEFORE_ALERT or first_frame - asked <= PARTIAL_SAY_S:
        return reason
    held = datetime.fromtimestamp(first_frame).strftime("%H:%M:%S")
    return f"{BEFORE_ALERT}; the ring held it only from {held}"


@dataclass
class PendingClip:
    start: float
    end: float
    event: MotionEvent
    reason: str
    queued_mono: float
    entry_id: str | None = None  # the id its early window took
    trigger: Literal["wake", "motion"] = "motion"  # wake: kept because the camera woke
    min_s: float | None = None  # shortest kept (None: --min)


def uncovered(
    start: float, end: float, covered: list[tuple[float, float]], *, min_s: float
) -> list[tuple[float, float]]:
    """The stretches of [start, end] no window in `covered` reaches, at least `min_s` long."""
    spans: list[tuple[float, float]] = []
    cursor = start
    for low, high in sorted(covered):
        if high <= cursor:
            continue
        if low > cursor:
            spans.append((cursor, min(low, end)))
        cursor = max(cursor, high)
        if cursor >= end:
            break
    if cursor < end:
        spans.append((cursor, end))
    return [(a, b) for a, b in spans if b - a >= min_s]


def chunks(start: float, end: float, size: float) -> list[tuple[float, float]]:
    """[start, end] in pieces of at most `size` (the last one may be shorter)."""
    out: list[tuple[float, float]] = []
    cursor = start
    while cursor < end - 1e-6:
        out.append((cursor, min(end, cursor + size)))
        cursor += size
    return out


OPEN_SEGMENT_LAG_S = 2 * CLUSTER_MS / 1000  # the open segment is on disk up to this far back


def readable(segments: list[Segment], now: float) -> list[Segment]:
    """The ring with its open segment counted as finished up to what is on disk (its
    clusters are flushed as they close), so a cut can use it."""
    out: list[Segment] = []
    for segment in segments:
        if segment.complete:
            out.append(segment)
            continue
        written = now - segment.start - OPEN_SEGMENT_LAG_S
        if written > 0:
            out.append(Segment(segment.path, segment.start, written, segment.size_bytes))
    return out


@dataclass(frozen=True)
class StreamResult:
    outcome: Outcome
    seconds: float  # how long the session lasted
    frames: int  # analysis frames received
    stop_reason: str
    detail: str
    clean_stop: bool


@dataclass
class _Counters:
    """Totals since start; the status line reports the difference to the last one."""

    events: int = 0
    clips: int = 0
    dropped: int = 0
    woken: int = 0  # woken streams the motion gate saw nothing in, kept whole
    incident: int = 0  # stretches kept because of incident mode
    presence: int = 0  # stretches kept while a person stood still (the presence watch)
    frames: int = 0  # analysis frames (sessions that ended)
    active: int = 0
    light: int = 0


class ContinuousCollector(Collector):
    def __init__(
        self,
        target: RtspTarget,
        settings: CollectSettings,
        continuous: ContinuousSettings,
        *,
        clock: Callable[[], float] = time.time,
        free: Callable[[Path], int] = free_bytes,
        detect: RtspTarget | None = None,
    ) -> None:
        super().__init__(target, settings, clock=clock)
        self.cont = continuous
        self.detect = detect  # a second stream of the camera for the motion gate
        self._ring_path = settings.dataset / RING_DIR  # where the ring is now
        self._scratch: Path | None = None  # clips are cut here first (the ring's own disk)
        self._separate = False  # the ring is on a disk of its own (not the dataset's)
        self._fallback_said = False  # the warning that the ring dir is missing was logged
        self._ring_short_said = False
        self._next_ring_check = 0.0
        self.ring = Ring(self._ring_path)
        self._free = free
        self._pending: list[PendingClip] = []
        self._detector: MotionDetector | None = None
        self._storm_spikes: deque[float] = deque()  # storm spike events, the last hour
        self._ring_limited_logged = False
        self._clips_blocked: str | None = None
        self._next_status = time.monotonic() + continuous.status_every_s
        self.counters = _Counters()
        self._reported = _Counters()
        self._short_streak = 0
        self._kept_this_run = 0
        self._early_ids: dict[float, str] = {}  # motion start → the id its early window took
        self._early_tasks: set[asyncio.Task[None]] = set()
        # the session in progress: when its first and last frames came, what was queued
        self._session_first: float | None = None
        self._session_last: float | None = None
        self._session_peak = 0.0
        self._session_windows: list[tuple[float, float]] = []
        self._incident_cursor: float | None = None  # kept up to here in incident mode
        # the presence watch's stay and how far it is kept (across stream sessions)
        self._presence_cursor: tuple[str, float] | None = None
        max_event = settings.max_seconds - continuous.preroll_s - continuous.postroll_s
        self._max_event_s = max(1.0, max_event)

    # --- the loop ---------------------------------------------------------------------

    async def run(self, stop: asyncio.Event) -> CollectStats:
        settings = self.settings
        for sub in (CLIPS_DIR, FRAMES_DIR):
            (settings.dataset / sub).mkdir(parents=True, exist_ok=True)
        self._acquire_lock()
        try:
            self._load_state()
            await self.place_ring(stop, wait=True)
            for meta in await adopt_leftovers(
                settings.dataset,
                camera=settings.camera,
                min_seconds=settings.min_seconds,
                rotation=settings.rotation,
                trigger="motion",
                scratch=self._scratch,
            ):
                self.stats.clips += 1
                logger.info(
                    "adopted %s left by an interrupted run (%s)",
                    meta.clip,
                    format_duration(meta.duration_s),
                )
            segments = await self.ring.scan(writing=False)
            motion = self.cont.motion
            logger.info(
                "collecting continuously from %s into %s · ring %s of %s, at most %s%s · "
                "clips %s to %s, pre-roll %s, post-roll %s · motion at %g fps, area %.2g%% "
                "to %.2g%%, %d mask(s) · rotate %d° · %s",
                self.target.redacted
                + ("" if self.detect is None else f" (motion from {self.detect.redacted})"),
                settings.dataset,
                format_size(sum(s.size_bytes for s in segments)),
                format_size(self.cont.ring_max_bytes),
                format_duration(self.cont.ring_max_age_s),
                self._ring_where(),
                format_duration(settings.min_seconds),
                format_duration(settings.max_seconds),
                format_duration(self.cont.preroll_s),
                format_duration(self.cont.postroll_s),
                motion.fps,
                motion.min_area * 100,
                motion.max_area * 100,
                len(motion.masks),
                settings.rotation,
                measure(settings.dataset, settings.limits, skip=(RING_DIR,)).describe(),
            )
            if self._pruner is not None:
                logger.info("%s", self._pruner.describe(settings.limits.max_dataset_bytes))
            while not stop.is_set():
                if await self._step(stop):
                    break
        finally:
            with contextlib.suppress(OSError):
                self.save_state()
            self._release_lock()
            self.state = "stopped"
        return self.stats

    async def _step(self, stop: asyncio.Event) -> bool:
        settings = self.settings
        floor = await self._floor_reason(writing=False)
        if floor is not None:
            if floor != self._disk_blocked:
                logger.warning(
                    "not recording: %s; checking again every %s",
                    floor,
                    format_duration(settings.disk_recheck_s),
                )
            self._blocked(floor)
            self.state = "disk_full"
            await self._wait(settings.disk_recheck_s, stop, watched=False)
            return False
        if self._disk_blocked is not None:
            logger.info(
                "disk guard clear again: %s free", format_size(self._free(settings.dataset))
            )
            self._blocked(None)

        self.state = "recording"
        result = await self._stream(stop)
        self.stats.sessions += 1
        self.stats.outcomes[result.outcome.value] = (
            self.stats.outcomes.get(result.outcome.value, 0) + 1
        )
        await self._housekeeping(writing=False)
        if stop.is_set() or (settings.once and self._kept_this_run):
            return True

        outcome = result.outcome
        self.state = "waiting"
        if outcome in (Outcome.recorded, Outcome.busy):
            self._answering_again()
        if outcome is Outcome.recorded:
            for other in Outcome:
                self._streak[other] = 0
            if result.seconds >= _LONG_SESSION_S:
                self._short_streak = 0
            else:
                self._short_streak += 1
            wait = backoff(max(1, self._short_streak), self.cont.reconnect_s)
            if settings.base_station:
                # a base station answers 404 while the camera sleeps: short wake after
                # short wake is how someone who stays looks, never a reason to wait
                # longer (on a test deployment 5, 10, 20 s waits left a camera blind in
                # the middle of an incident)
                wait = settings.base_reconnect_s
            logger.info(
                "stream ended after %s (%s); reconnecting in %s",
                format_duration(result.seconds),
                result.stop_reason,
                format_duration(wait),
            )
            await self._wait(wait, stop, watched=False)
            return False
        for other in Outcome:
            if other is not outcome:
                self._streak[other] = 0
        self._streak[outcome] = self._streak.get(outcome, 0) + 1
        self._short_streak = 0
        if outcome is Outcome.busy and settings.base_station:
            self.state = "asleep"
            await self._asleep_at_base(self._streak[outcome], stop)
            return False
        await self._back_off(outcome, self._streak[outcome], result.detail, stop, watched=False)
        return False

    # --- one session --------------------------------------------------------------------

    async def _stream(self, stop: asyncio.Event) -> StreamResult:
        settings, cont = self.settings, self.cont
        await self.place_ring(stop, wait=False)
        ring_dir = self._ring_path
        ring_dir.mkdir(parents=True, exist_ok=True)
        command = continuous_command(
            binary("ffmpeg"),
            self.target.url,
            ring_dir,
            segment_s=cont.segment_s,
            silence_s=settings.silence_s,
            motion=cont.motion if self.detect is None else None,
            hwaccel=cont.hwaccel,
            wallclock=settings.wallclock_timestamps,
            # a base station's camera stamps its sound on a clock that drifts from its
            # picture's (yard, 1.12: 137 s → 146 s in half an hour); cut by the sound's
            # time, the ring gave clips a picture from minutes earlier and early windows
            # none at all (ADR-0050)
            sound=not settings.base_station,
        )
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE if self.detect is None else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        procs = [proc]
        analyser = proc  # the process whose stdout carries the motion frames
        if self.detect is not None:
            try:
                analyser = await asyncio.create_subprocess_exec(
                    *detect_command(
                        binary("ffmpeg"), self.detect.url, silence_s=settings.silence_s,
                        motion=cont.motion, hwaccel=cont.hwaccel,
                    ),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )  # fmt: skip
            except BaseException:
                await ask_to_finish(proc)
                await wait_or_force(proc)
                raise
            procs.append(analyser)
        assert analyser.stdout is not None and proc.stderr is not None
        stderr_tail: deque[str] = deque(maxlen=_STDERR_LINES)

        async def drain_stderr(one: asyncio.subprocess.Process, prefix: str) -> None:
            assert one.stderr is not None
            while line := await one.stderr.readline():
                text = line.decode("utf-8", errors="replace").rstrip()
                stderr_tail.append(prefix + text)

        scorer = FrameScorer(cont.motion)
        detector = MotionDetector(
            cont.motion, max_event_s=self._max_event_s, spike_times=self._storm_spikes
        )
        self._detector = detector
        frames = 0
        last_frame_mono: float | None = None
        self._session_first = self._session_last = None
        self._session_peak = 0.0
        self._session_windows = []
        self._incident_cursor = None

        async def read_frames() -> None:
            nonlocal frames, last_frame_mono
            assert analyser.stdout is not None
            size = cont.motion.frame_bytes
            while True:
                try:
                    data = await analyser.stdout.readexactly(size)
                except (asyncio.IncompleteReadError, ConnectionError):
                    return
                frames += 1
                last_frame_mono = time.monotonic()
                at = self._clock()
                if self._session_first is None:
                    self._session_first = at
                self._session_last = at
                area = scorer.area(data)
                if area <= cont.motion.max_area:
                    self._session_peak = max(self._session_peak, area)
                event = detector.feed(area, at)
                if event is not None:
                    self._queue(event, event_reason(event))
                if (storm := detector.storm_report()) is not None:
                    logger.info(
                        "storm: changed area over the last %.0f s median %.2f%%, p90 %.2f%%; "
                        "a spike from %.2f%% (%g × median); %d of %d spike clips this hour",
                        STORM_BASELINE_S, storm.median * 100, storm.p90 * 100,
                        storm.threshold * 100, STORM_SPIKE_FACTOR, storm.spikes,
                        STORM_SPIKES_PER_HOUR,
                    )  # fmt: skip

        stderr_tasks = [
            asyncio.create_task(drain_stderr(one, "" if one is proc else "detect: "))
            for one in procs
        ]
        reader = asyncio.create_task(read_frames())

        async def first_exit() -> None:  # either stream ending ends the session
            waits = [asyncio.ensure_future(one.wait()) for one in procs]
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for wait in waits:
                    wait.cancel()

        exited = asyncio.create_task(first_exit())
        started = last_tick = time.monotonic()
        first_frame_deadline = PROBE_US / 1_000_000 + cont.stall_s
        stop_reason: str | None = None
        try:
            while not exited.done():
                await asyncio.wait({exited}, timeout=_TICK_S)
                now = time.monotonic()
                flowing = last_frame_mono is not None and now - last_frame_mono < _FLOWING_S
                if flowing and self._clips_blocked is None:
                    self.stats.watched_s += now - last_tick
                last_tick = now
                if exited.done():
                    break
                if stop.is_set() or (settings.once and self._kept_this_run):
                    stop_reason = "stopped by the collector"
                elif (floor := await self._floor_reason(writing=True)) is not None:
                    stop_reason = f"disk guard: {floor}"
                elif last_frame_mono is None and now - started > first_frame_deadline:
                    stop_reason = f"no video within {first_frame_deadline:.0f} s"
                elif last_frame_mono is not None and now - last_frame_mono > cont.stall_s:
                    stop_reason = f"no video for {cont.stall_s:.0f} s"
                elif self._ring_dir_back(now):
                    stop_reason = "the ring's own disk is there again: moving the ring to it"
                if stop_reason is not None:
                    break
                self._maybe_early()
                self._keep_incident(final=False)
                self._keep_presence(final=False)
                await self._housekeeping(writing=True)
                self._status()
                if now - self._last_save > 60:
                    with contextlib.suppress(OSError):
                        self.save_state()
        finally:
            if stop_reason is not None or len(procs) > 1:
                for one in procs:
                    await ask_to_finish(one)
            clean = all([await wait_or_force(one) for one in procs])
            with contextlib.suppress(Exception):
                await asyncio.wait_for(reader, timeout=5)
            for task in stderr_tasks:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(task, timeout=5)
            exited.cancel()
            self.counters.frames += detector.frames
            self.counters.active += detector.active_frames
            self.counters.light += detector.light_frames
            tail = detector.flush()
            if tail is not None:
                self._queue(tail, "stream ended during motion")
            self._detector = None
            self._keep_woken(frames)
            self._keep_incident(final=True)
            self._keep_presence(final=True)

        stderr = self.target.scrub("\n".join(stderr_tail))
        if self.detect is not None:
            stderr = self.detect.scrub(stderr)
        outcome = classify(
            stderr,
            media_seconds=frames / cont.motion.fps,
            bytes_written=1 if frames else 0,
        )
        if stop_reason is None:
            stop_reason = "stream ended" if outcome is Outcome.recorded else outcome.value
        return StreamResult(
            outcome=outcome,
            seconds=time.monotonic() - started,
            frames=frames,
            stop_reason=stop_reason,
            detail=" | ".join(line for line in stderr.splitlines() if line.strip())[-400:],
            clean_stop=clean,
        )

    def _queue(self, event: MotionEvent, reason: str) -> None:
        start, end = clip_window(
            event,
            preroll_s=self.cont.preroll_s,
            postroll_s=self.cont.postroll_s,
            min_s=self.settings.min_seconds,
            max_s=self.settings.max_seconds,
        )
        entry_id = self._early_ids.pop(event.start, None)
        self._pending.append(
            PendingClip(start, end, event, reason, time.monotonic(), entry_id)
        )
        self._session_windows.append((start, end))
        self.counters.events += 1

    def _queue_span(
        self, start: float, end: float, reason: str, *, min_s: float | None = None
    ) -> None:
        """A stretch kept without a motion event: a woken stream, incident mode, or a
        person standing still (the presence watch)."""
        span = MotionEvent(
            start=start, end=end, active_s=0.0, peak_area=round(self._session_peak, 4),
            capped=False,
        )  # fmt: skip
        self._pending.append(
            PendingClip(start, end, span, reason, time.monotonic(), None, trigger="wake",
                        min_s=self.min_keep_s() if min_s is None else min_s)
        )  # fmt: skip
        self._session_windows.append((start, end))

    def _keep_woken(self, frames: int) -> None:
        """A base station's camera woke and streamed, and the motion gate cut nothing out
        of it: the wake is evidence by itself (the camera's own motion sensor fired), so
        the whole stream is kept as a clip. Never dropped silently (ADR-0022, 17.11: five
        woken streams in an incident left nothing to judge). A stream longer than --max is
        a camera that streams all the time: the gate's clips are what it keeps."""
        first, last = self._session_first, self._session_last
        if not self.settings.base_station or first is None or last is None or frames == 0:
            return
        if self._session_windows or last - first > self.settings.max_seconds:
            return
        start = first - self.cont.preroll_s
        self._queue_span(start, last + 0.5, "camera woke; the motion gate saw nothing")
        self.counters.woken += 1

    def _keep_incident(self, *, final: bool) -> None:
        """Incident mode: every stretch of this session since the incident began that no
        clip covers is kept too, in pieces of `incident_chunk_s` while the stream goes on
        (an alert minutes ago is waiting for them), the rest when it ends."""
        mode = self.incident()
        first, last = self._session_first, self._session_last
        if mode is None or first is None or last is None:
            if not final:
                self._incident_cursor = None
            return
        detector = self._detector
        if not final and detector is not None and detector.busy:
            return  # the motion clip in progress covers this
        cursor = self._incident_cursor
        if cursor is None:
            # from `record_from` (ADR-0048): the minute before the alert, out of the ring
            cursor = max(first - self.cont.preroll_s, mode.keep_from - self.cont.preroll_s)
        end = last + 0.5
        if not final and end - cursor < self.cont.incident_chunk_s:
            return
        spans = incident_spans(
            cursor, end, self._session_windows, since=mode.since,
            chunk_s=self.cont.incident_chunk_s,
        )  # fmt: skip
        for start, stop, reason in spans:
            self._queue_span(start, stop, reason)
            self.counters.incident += 1
        self._incident_cursor = end

    def _keep_presence(self, *, final: bool) -> None:
        """The presence watch (ADR-0051): while serve finds a person standing still in
        this camera's view, the stretches of this session from the stay's `since` that no
        clip covers are kept out of the ring, in clips of its `chunk_s`; once the stay is
        over (its `until` passed), the rest up to `until`. Each stretch is kept once, a
        stretch incident mode kept already is not kept again."""
        keep = self.presence_keep()
        first, last = self._session_first, self._session_last
        if keep is None or first is None or last is None:
            return
        detector = self._detector
        if not final and detector is not None and detector.busy:
            return  # the motion clip in progress covers this
        kept = self._presence_cursor
        cursor = max(
            kept[1] if kept is not None and kept[0] == keep.stay else keep.since,
            first - self.cont.preroll_s,
        )
        end = min(last + 0.5, keep.until)
        if not (final or not keep.active(self._clock())):
            end = cursor + math.floor(max(0.0, end - cursor) / keep.chunk_s) * keep.chunk_s
        if end - cursor < PRESENCE_MIN_S:
            self._presence_cursor = (keep.stay, cursor)
            return
        for low, high in uncovered(cursor, end, self._session_windows, min_s=PRESENCE_MIN_S):
            for start, stop in chunks(low, high, keep.chunk_s):
                self._queue_span(start, stop, PRESENCE_STRETCH, min_s=PRESENCE_MIN_S)
                self.counters.presence += 1
        self._presence_cursor = (keep.stay, end)

    def _maybe_early(self) -> None:
        """`--early`: once a motion event has run `early_s`, its first seconds (with the
        pre-roll) go to .early/ while it goes on; its clip gets the same id."""
        early_s = self.settings.early_s
        detector = self._detector
        if early_s <= 0 or detector is None or not detector.busy:
            return
        start = detector.open_since
        if start is None or start in self._early_ids:
            return
        if self._clock() - start < early_s + OPEN_SEGMENT_LAG_S:
            return
        self._early_ids[start] = ""  # taken; the id once written
        task = asyncio.create_task(self._write_early_window(start))
        self._early_tasks.add(task)
        task.add_done_callback(self._early_tasks.discard)
        for old in [k for k in self._early_ids if k < start - 3600]:
            del self._early_ids[old]

    async def _write_early_window(self, start: float) -> None:
        settings = self.settings
        try:
            segments = readable(await self.ring.scan(writing=True), self._clock())
            pieces = plan_cut(segments, start - self.cont.preroll_s, start + settings.early_s)
            if not pieces:
                return
            part = self._cut_path(start, 64 * MB).with_name(f"{int(start * 1000)}-early.mkv")
            entry_id = reserve_id(settings.dataset, pieces[0].wall_start)
            try:
                await cut(pieces, part)
                meta = await write_early(
                    part,
                    settings.dataset,
                    entry_id=entry_id,
                    camera=settings.camera,
                    started_at=pieces[0].wall_start,
                    window_s=pieces[-1].wall_end - pieces[0].wall_start + 1.0,
                    rotation=settings.rotation,
                    timeline={"motion": start, "first_frame": pieces[0].wall_start},
                )
            finally:
                part.unlink(missing_ok=True)
            if meta is not None and start in self._early_ids:
                self._early_ids[start] = entry_id
                logger.info("early window %s · motion since %s", entry_id,
                            datetime.fromtimestamp(start).strftime("%H:%M:%S"))
        except Exception:  # crash containment: an early window never stops the stream
            logger.exception("early window failed; the clip follows as usual")

    # --- disk ---------------------------------------------------------------------------

    async def _floor_reason(self, *, writing: bool) -> str | None:
        """Below the free-space floor even after the ring gave up all it can: why."""
        limits = self.settings.limits
        dataset = self.settings.dataset
        if self._free(dataset) >= limits.min_free_bytes:
            return None
        if self._separate:  # the ring is on another disk: giving it up frees nothing here
            return (
                f"only {format_size(self._free(dataset))} free on the disk, the floor is "
                f"{format_size(limits.min_free_bytes)} (--min-free)"
            )
        segments = await self.ring.scan(writing=writing)
        freed = self.ring.trim(
            segments, max_bytes=0, max_age_s=self.cont.ring_max_age_s, now=self._clock(),
            keep_from=self._keep_from(), min_keep=MIN_RING_SEGMENTS,
        )  # fmt: skip
        if freed:
            logger.info(
                "free space below the floor: the ring gave up %d segment(s), %s",
                len(freed),
                format_size(sum(s.size_bytes for s in freed)),
            )
        free = self._free(dataset)
        if free >= limits.min_free_bytes:
            return None
        return (
            f"only {format_size(free)} free on the disk, the floor is "
            f"{format_size(limits.min_free_bytes)} (--min-free)"
        )

    def _keep_from(self) -> float | None:
        """The oldest moment a clip still needs from the ring."""
        needed = [pending.start for pending in self._pending]
        detector = self._detector
        if detector is not None and detector.open_since is not None:
            needed.append(detector.open_since - self.cont.preroll_s)
        return min(needed) - 1.0 if needed else None

    # --- cutting clips and trimming the ring --------------------------------------------

    async def _housekeeping(self, *, writing: bool) -> None:
        """Cut every clip whose video is complete, then trim the ring. Never raises."""
        try:
            segments = await self.ring.scan(writing=writing)
            complete_end = max((s.end for s in segments if s.complete), default=0.0)
            waited_too_long = 2 * self.cont.segment_s + 30
            on_disk = readable(segments, self._clock())
            written_end = max((s.end for s in on_disk), default=0.0)
            for pending in list(self._pending):
                ready = (
                    not writing
                    or complete_end >= pending.end
                    or written_end >= pending.end  # the open segment has it already
                    or time.monotonic() - pending.queued_mono > waited_too_long
                )
                if ready:
                    self._pending.remove(pending)
                    await self._cut(pending, on_disk)
            await self._trim(writing=writing)
        except Exception:  # crash containment: a bad segment never stops the stream
            logger.exception("ring housekeeping failed; continuing")

    async def _trim(self, *, writing: bool) -> None:
        segments = await self.ring.scan(writing=writing)
        ring_bytes = sum(s.size_bytes for s in segments)
        if self._separate:
            self._trim_separate(segments, ring_bytes)
            return
        free = self._free(self.settings.dataset)
        room = ring_bytes + free - self.settings.limits.min_free_bytes - CLIP_RESERVE_BYTES
        budget = max(0, min(self.cont.ring_max_bytes, room))
        if budget < self.cont.ring_max_bytes and ring_bytes > budget:
            if not self._ring_limited_logged:
                logger.warning(
                    "free space limits the ring to %s (of %s): it keeps %s above the "
                    "--min-free floor for clips",
                    format_size(budget),
                    format_size(self.cont.ring_max_bytes),
                    format_size(CLIP_RESERVE_BYTES),
                )
                self._ring_limited_logged = True
        elif budget >= self.cont.ring_max_bytes:
            self._ring_limited_logged = False
        now = self._clock()
        # the last `ring_min_age` stays even past --ring-size, unless the disk needs it
        young = budget >= self.cont.ring_max_bytes and room > ring_bytes
        self.ring.trim(
            segments,
            max_bytes=budget,
            max_age_s=self.cont.ring_max_age_s,
            now=now,
            keep_from=self._keep_from(),
            min_keep=MIN_RING_SEGMENTS,
            keep_after=now - self.cont.ring_min_age_s if young else None,
        )

    async def _cut(self, pending: PendingClip, segments: list[Segment]) -> None:
        settings = self.settings
        moment = datetime.fromtimestamp(pending.event.start).strftime("%H:%M:%S")
        pieces = plan_cut(segments, pending.start, pending.end)
        if not pieces:
            if pending.reason == BEFORE_ALERT:
                logger.info("before the alert, %s: the ring no longer holds it", moment)
                return
            self._drop(f"motion at {moment} not kept: the ring holds no video for it")
            return
        reason = held_reason(pending.reason, pending.start, pieces[0].wall_start)
        if reason != pending.reason:
            logger.info("before the alert, %s: %s", moment, reason.split("; ", 1)[-1])
        need = 2 * sum(piece.estimated_bytes for piece in pieces) + FRAMES_RESERVE_BYTES
        disk = await self._prune(
            measure(settings.dataset, settings.limits, skip=(RING_DIR,)),
            skip=(RING_DIR,),
            need_bytes=need,
        )
        blocked = disk.blocked_reason
        if blocked is None and need > disk.clip_allowance_bytes:
            blocked = f"the clip needs about {format_size(need)}, {disk.describe()}"
        if blocked is not None:  # every lost clip is a warning, and counted for /status
            blocked = self._with_prune_note(blocked, disk)
            logger.warning("motion at %s not kept: %s; the ring keeps recording", moment, blocked)
            self._clips_blocked = blocked
            self.counters.dropped += 1
            self.not_kept()
            return
        if self._clips_blocked is not None:
            logger.info("clips can be kept again: %s", disk.describe())
            self._clips_blocked = None

        part = self._cut_path(pending.start, need // 2)
        try:
            await cut(pieces, part)
        except MediaToolError as exc:
            part.unlink(missing_ok=True)
            self._drop(f"motion at {moment} not kept: {exc}")
            return
        event = pending.event
        meta = await finalize(
            part,
            settings.dataset,
            camera=settings.camera,
            started_at=pieces[0].wall_start,
            ended_at=pieces[-1].wall_end,
            stop_reason=reason,
            min_seconds=self.min_keep_s() if pending.min_s is None else pending.min_s,
            rotation=settings.rotation,
            trigger=pending.trigger,
            motion=MotionInfo(
                active_s=event.active_s,
                peak_area=event.peak_area,
                capped=event.capped,
                preroll_s=self.cont.preroll_s,
                postroll_s=self.cont.postroll_s,
            ),
            timeline={"motion": event.start, "motion_end": event.end},
            entry_id=pending.entry_id or None,
        )
        if meta is None:
            self.counters.dropped += 1
            return
        self.stats.clips += 1
        self.stats.seconds_recorded += meta.duration_s
        self.stats.bytes_recorded += meta.size_bytes
        self.counters.clips += 1
        self._kept_this_run += 1
        if pending.trigger == "wake":
            logger.info(
                "clip %s · %s · %s · %d frames · %s", meta.id, format_duration(meta.duration_s),
                format_size(meta.size_bytes), len(meta.frames), pending.reason,
            )  # fmt: skip
        else:
            logger.info(
                "clip %s · %s · %s · %d frames · motion %s, peak %.1f%% of the frame%s",
                meta.id,
                format_duration(meta.duration_s),
                format_size(meta.size_bytes),
                len(meta.frames),
                format_duration(event.active_s),
                event.peak_area * 100,
                event_note(event),
            )
        with contextlib.suppress(OSError):
            self.save_state()

    def _drop(self, message: str) -> None:
        self.counters.dropped += 1
        logger.warning("%s", message)
        self.not_kept()

    def gate_totals(self) -> _Counters:
        """Counters including the session still running."""
        now = _Counters(**vars(self.counters))
        detector = self._detector
        if detector is not None:
            now.frames += detector.frames
            now.active += detector.active_frames
            now.light += detector.light_frames
        return now

    def _status(self) -> None:
        if time.monotonic() < self._next_status:
            return
        self._next_status = time.monotonic() + self.cont.status_every_s
        now, last = self.gate_totals(), self._reported
        self._reported = now
        segments = [p for p in self._ring_path.glob("*.mkv") if p.is_file()]
        ring_bytes = sum(p.stat().st_size for p in segments)
        frames = now.frames - last.frames
        logger.info(
            "status · last %s: %d motion event(s), %d clip(s) kept, %d dropped, %d woken "
            "stream(s) kept whole, %d incident stretch(es), %d kept for a person standing "
            "still · motion in "
            "%.1f%% of analysed frames, light changes in %.1f%% · ring %s in %d segment(s)%s · "
            "%s free",
            format_duration(self.cont.status_every_s),
            now.events - last.events,
            now.clips - last.clips,
            now.dropped - last.dropped,
            now.woken - last.woken,
            now.incident - last.incident,
            now.presence - last.presence,
            100 * (now.active - last.active) / max(1, frames),
            100 * (now.light - last.light) / max(1, frames),
            format_size(ring_bytes),
            len(segments),
            self._ring_where(),
            format_size(self._free(self.settings.dataset)),
        )

    # --- where the ring lives (--ring-dir, ADR-0035) --------------------------------------

    def _ring_home(self) -> Path | None:
        """`<ring_dir>/<camera>/` with its `ring/` and `.partial/`, or None when the ring
        dir is missing (a RAM disk not mounted yet), cannot be written to or is full."""
        ring_dir = self.cont.ring_dir
        if ring_dir is None or not ring_dir.is_dir():
            return None
        home = ring_dir / self.settings.camera
        try:
            for sub in (RING_DIR, PARTIAL_DIR):
                (home / sub).mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        return home

    def _same_disk(self, path: Path) -> bool:
        try:
            return path.stat().st_dev == self.settings.dataset.stat().st_dev
        except OSError:
            return False

    async def place_ring(self, stop: asyncio.Event, *, wait: bool) -> None:
        """Put the ring in `--ring-dir` when it is there; otherwise in the dataset with a
        warning (waiting up to `ring_wait_s` first when `wait`). Called before each
        session: a ring dir that appeared is used from the next one on."""
        cont = self.cont
        if cont.ring_dir is None:
            return
        deadline = time.monotonic() + (cont.ring_wait_s if wait else 0.0)
        home = self._ring_home()
        if home is not None and self._ring_full(home):
            home = None  # a full ring disk is as good as none: ffmpeg would fail at once
        said = False
        while home is None and wait and time.monotonic() < deadline and not stop.is_set():
            if not said:
                logger.warning(
                    "the ring dir %s is not there (a RAM disk not mounted yet?); waiting up to "
                    "%s for it",
                    cont.ring_dir,
                    format_duration(cont.ring_wait_s),
                )
                said = True
            await self._wait(min(2.0, cont.ring_wait_s), stop, watched=False)
            home = self._ring_home()
        self._next_ring_check = time.monotonic() + cont.ring_check_s
        if home is None:
            fallback = self.settings.dataset / RING_DIR
            if self._ring_path != fallback or not self._fallback_said:
                logger.warning(
                    "the ring dir %s is missing or full: the ring is kept in %s on the "
                    "dataset's disk until it is back (checked every %s)",
                    cont.ring_dir,
                    fallback,
                    format_duration(cont.ring_check_s),
                )
                self._fallback_said = True
            for leftover in (fallback, self.settings.dataset / PARTIAL_DIR):
                if leftover.is_symlink() and not leftover.exists():
                    # a link to a RAM disk that is gone (a hand-made setup): useless now
                    logger.warning("removing %s: it points to %s, which is gone", leftover,
                                   os.readlink(leftover))
                    leftover.unlink(missing_ok=True)
            self._use_ring(fallback, scratch=None, separate=False)
            return
        ring = home / RING_DIR
        separate = not self._same_disk(home)
        if ring != self._ring_path or self._fallback_said:
            if not separate:
                logger.warning(
                    "the ring dir %s is on the same disk as the dataset: if it should be a "
                    "RAM disk, the RAM disk is not mounted",
                    cont.ring_dir,
                )
            logger.info(
                "the ring is in %s (%s free there)", ring, format_size(self._free(home))
            )
            self._forget_disk_ring(ring)
            self._fallback_said = False
        self._use_ring(ring, scratch=home / PARTIAL_DIR, separate=separate)

    def _use_ring(self, ring: Path, *, scratch: Path | None, separate: bool) -> None:
        if ring != self._ring_path:
            self._ring_path = ring
            self.ring = Ring(ring)
            self._ring_short_said = False
        self._scratch = scratch if separate else None
        self._separate = separate

    def _ring_full(self, home: Path) -> bool:
        """Below the ring disk's floor with nothing of ours there to give up."""
        if self._same_disk(home):
            return False
        mine = sum(p.stat().st_size for p in (home / RING_DIR).glob("*.mkv") if p.is_file())
        return mine == 0 and self._free(home) < self.cont.ring_min_free_bytes

    def _forget_disk_ring(self, ring: Path) -> None:
        """The ring moved to its own disk: the segments of the fallback ring in the dataset
        are not needed any more (every clip waiting for them was cut when the session
        ended). Never through a symlink, never the ring itself."""
        old = self.settings.dataset / RING_DIR
        if old.is_symlink() or not old.is_dir():
            return
        try:
            if os.path.realpath(old) == os.path.realpath(ring):
                return
            freed = 0
            for path in old.iterdir():
                if name_time(path.name) is not None and path.is_file():
                    freed += path.stat().st_size
                    path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("the old ring in %s was not cleared: %s", old, exc)
            return
        if freed:
            logger.info("cleared the fallback ring in %s, %s freed", old, format_size(freed))

    def _ring_dir_back(self, now_mono: float) -> bool:
        """On the fallback ring: has the ring dir appeared? (Looked at every
        `ring_check_s`; ending the session moves the ring there, a few seconds' gap.)"""
        if self.cont.ring_dir is None or self._ring_path != self.settings.dataset / RING_DIR:
            return False
        if now_mono < self._next_ring_check:
            return False
        self._next_ring_check = now_mono + self.cont.ring_check_s
        home = self._ring_home()
        return home is not None and not self._same_disk(home) and not self._ring_full(home)

    def _ring_where(self) -> str:
        if self.cont.ring_dir is None:
            return ""
        if self._separate:
            return f" in {self._ring_path} ({format_size(self._free(self._ring_path))} free)"
        return f" in {self._ring_path}"

    def _trim_separate(self, segments: list[Segment], ring_bytes: int) -> None:
        """A ring on its own disk: at most --ring-size, and never into that disk's last
        `ring_min_free_bytes` (the rings of other cameras and the clips being cut share
        it). No minimum age: one camera's ring must not grow into another's room."""
        free = self._free(self._ring_path)
        room = ring_bytes + free - self.cont.ring_min_free_bytes
        budget = max(0, min(self.cont.ring_max_bytes, room))
        if budget < self.cont.ring_max_bytes and ring_bytes > budget:
            if not self._ring_short_said:
                logger.warning(
                    "the ring's disk has %s free: the ring is held to %s (of %s) to keep %s "
                    "free there",
                    format_size(free),
                    format_size(budget),
                    format_size(self.cont.ring_max_bytes),
                    format_size(self.cont.ring_min_free_bytes),
                )
                self._ring_short_said = True
        elif budget >= self.cont.ring_max_bytes:
            self._ring_short_said = False
        self.ring.trim(
            segments,
            max_bytes=budget,
            max_age_s=self.cont.ring_max_age_s,
            now=self._clock(),
            keep_from=self._keep_from(),
            min_keep=MIN_RING_SEGMENTS,
        )

    def _cut_path(self, start: float, need_bytes: int) -> Path:
        """Where a clip is cut before it is remuxed into the dataset: next to a ring on its
        own disk when it fits there (the SSD then sees only the MP4), else the dataset's
        `.partial/`."""
        scratch = self._scratch
        if scratch is not None and self._separate:
            try:
                room = self._free(scratch) - self.cont.ring_min_free_bytes
            except OSError:
                room = 0
            if room > need_bytes:
                return scratch / f"{int(start * 1000)}{PART_SUFFIX}"
        return partial_path(self.settings.dataset, start)
