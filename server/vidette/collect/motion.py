"""Motion gate for `vidette collect --continuous`: frame differences, masks, smoothing.

ffmpeg does the pixel work. It decodes the stream a second time, keeps a few frames per
second, shrinks them to 256×144 grey and emits `|frame − previous frame|` (the `tblend`
difference filter). This module only counts: how many pixels of each difference image
changed by more than `pixel_threshold`, outside the masked regions, as a fraction of the
unmasked area. No image library, no numpy: `bytes.translate` and `bytes.count` do the
counting in C, about 0.1 ms per frame.

From that changed area per frame to motion events:

- **Area band.** A frame counts as active when its changed area is between `min_area`
  (default 0.1 % of the frame: a person far down the street still passes) and `max_area`
  (default 40 %: more than that at once is light, not motion: a cloud, headlights
  sweeping the wall, the camera switching to infrared at dusk).
- **Duration.** An event opens only after `min_motion_s` of active frames (default 1 s)
  without a quiet gap longer than `gap_s`. A leaf flicking once or a single noisy frame
  never opens one.
- **Gap.** An open event ends after `gap_s` (default 2 s) without an active frame, so a
  person pausing at the gate stays one event.
- **Length cap.** An event longer than `max_event_s` is closed there (marked `capped`),
  and the detector is *saturated* until `gap_s` of quiet: a tree in a storm produces one
  capped clip, not one every two minutes.
- **Storm mode.** While saturated (heavy rain: motion in most frames for an hour) the
  gate keeps the median changed area of the last minute as a baseline. A *spike*, a frame
  between `max(min_area, 2.5 × baseline)` and `max_area`, that lasts 1.5 s (spike frames
  with no break longer than `gap_s`) opens an event capped at 30 s ("storm spike"); it
  closes back into saturated. At most 12 spikes an hour per camera. After 10 minutes
  without a clip a 20 s "storm sample" of the last moments is kept anyway. Every minute
  the baseline's median and 90th percentile are reported, for tuning the factor.
- **Masks.** Regions as fractions of the frame the camera sends (before `--rotate`). The
  default masks the top-right strip where Eufy (and most cameras) burn in the date and
  time: the clock changes every second and would otherwise be "motion" forever.

The thresholds are deliberately permissive: a dataset collector would rather keep a few
boring clips (the VLM drafts and the person labelling discard them) than miss a visitor.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum

ANALYSIS_WIDTH, ANALYSIS_HEIGHT = 256, 144

# Storm mode: what the gate does while saturated (after a capped event, until quiet).
STORM_BASELINE_S = 60.0  # the baseline is the median changed area over this many seconds
STORM_SPIKE_FACTOR = 2.5  # a spike frame changes at least this many times the baseline
STORM_SPIKE_MIN_S = 1.5  # spike frames (no break longer than gap_s) that open a spike event
STORM_SPIKE_EVENT_S = 30.0  # a spike event's length cap (instead of max_event_s)
STORM_SPIKES_PER_HOUR = 12  # spike events per rolling hour per camera; samples not counted
STORM_SPIKE_WINDOW_S = 3600.0  # the rolling hour of that limit
STORM_SAMPLE_AFTER_S = 600.0  # no clip for this long while saturated: a storm sample
STORM_SAMPLE_S = 20.0  # a storm sample: the last this many seconds
STORM_REPORT_EVERY_S = 60.0  # the baseline's median and p90, for the log


class MaskError(ValueError):
    pass


@dataclass(frozen=True)
class Region:
    """A rectangle as fractions (0..1) of the frame as the camera sends it."""

    x: float
    y: float
    w: float
    h: float

    @classmethod
    def parse(cls, text: str) -> Region:
        """`x,y,w,h` as fractions (`0.6,0,0.4,0.1`) or percentages (`60%,0,40%,10%`)."""
        parts = [part.strip() for part in text.split(",")]
        if len(parts) != 4:
            raise MaskError(
                f"mask '{text}' must be x,y,w,h (fractions of the frame, e.g. "
                "0.6,0,0.4,0.1 for the top-right strip)"
            )
        values: list[float] = []
        for part in parts:
            try:
                value = float(part[:-1]) / 100 if part.endswith("%") else float(part)
            except ValueError:
                raise MaskError(f"mask '{text}': '{part}' is not a number") from None
            values.append(value)
        x, y, w, h = values
        if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1):
            raise MaskError(f"mask '{text}': x and y must be in [0, 1), w and h in (0, 1]")
        if x + w > 1.0001 or y + h > 1.0001:
            raise MaskError(f"mask '{text}' reaches outside the frame (x + w and y + h ≤ 1)")
        return cls(x, y, min(w, 1 - x), min(h, 1 - y))

    def pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        """(x0, y0, x1, y1) in a `width`×`height` image, rounded outwards."""
        x0, y0 = math.floor(self.x * width), math.floor(self.y * height)
        x1 = min(width, math.ceil((self.x + self.w) * width))
        y1 = min(height, math.ceil((self.y + self.h) * height))
        return x0, y0, x1, y1

    def __str__(self) -> str:
        return f"{self.x:g},{self.y:g},{self.w:g},{self.h:g}"


# The date and time overlay: Eufy burns it into the top-right corner of the picture as
# the camera sends it (also when the camera hangs on its side: the overlay stays
# horizontal, the scene turns).
OVERLAY_MASK = Region(0.6, 0.0, 0.4, 0.1)


def parse_fraction(text: str) -> float:
    """`0.5%` → 0.005, `0.005` → 0.005, `40%` → 0.4."""
    raw = text.strip()
    try:
        value = float(raw[:-1]) / 100 if raw.endswith("%") else float(raw)
    except ValueError:
        raise ValueError(f"'{text}' is not a fraction; use e.g. 0.1% or 0.001") from None
    if not 0 < value <= 1:
        raise ValueError(f"'{text}' must be more than 0 and at most 100%")
    return value


@dataclass(frozen=True)
class MotionSettings:
    fps: float = 4.0
    width: int = ANALYSIS_WIDTH
    height: int = ANALYSIS_HEIGHT
    pixel_threshold: int = 25  # grey levels (of 255) a pixel must change by
    min_area: float = 0.001  # of the unmasked frame
    max_area: float = 0.4  # above this a frame is a light change, not motion
    min_motion_s: float = 1.0
    gap_s: float = 2.0
    masks: tuple[Region, ...] = (OVERLAY_MASK,)

    def __post_init__(self) -> None:
        if not 1 <= self.pixel_threshold <= 254:
            raise ValueError("--motion-threshold must be between 1 and 254 grey levels")
        if not 0 < self.min_area < self.max_area <= 1:
            raise ValueError("--motion-area must be smaller than --motion-max-area")
        if not 0.5 <= self.fps <= 15:
            raise ValueError("--motion-fps must be between 0.5 and 15")

    @property
    def frame_bytes(self) -> int:
        return self.width * self.height

    def filter_graph(self) -> str:
        """ffmpeg's half: fps, shrink, grey, difference to the previous frame."""
        return (
            f"fps={self.fps:g},scale={self.width}:{self.height}:flags=area,format=gray,"
            "tblend=all_mode=difference"
        )


class FrameScorer:
    """Changed area of one difference image, ignoring masked pixels."""

    def __init__(self, settings: MotionSettings) -> None:
        self.width, self.height = settings.width, settings.height
        self._table = bytes(1 if level >= settings.pixel_threshold else 0 for level in range(256))
        masked = bytearray(self.width * self.height)
        for region in settings.masks:
            x0, y0, x1, y1 = region.pixels(self.width, self.height)
            for row in range(y0, y1):
                masked[row * self.width + x0 : row * self.width + x1] = b"\x01" * (x1 - x0)
        self.masked_pixels = masked.count(1)
        self.unmasked_pixels = len(masked) - self.masked_pixels
        if self.unmasked_pixels < len(masked) // 10:
            raise MaskError("the masks cover more than 90 % of the frame; nothing left to watch")
        self._spans = _runs(masked)

    def area(self, diff: bytes) -> float:
        if len(diff) != self.width * self.height:
            raise ValueError(f"expected {self.width}×{self.height} grey bytes, got {len(diff)}")
        binary = diff.translate(self._table)
        changed = binary.count(1) - sum(binary.count(1, start, end) for start, end in self._spans)
        return changed / self.unmasked_pixels


def _runs(mask: bytearray) -> list[tuple[int, int]]:
    """[start, end) spans of consecutive 1s."""
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for index, value in enumerate(mask):
        if value and start is None:
            start = index
        elif not value and start is not None:
            spans.append((start, index))
            start = None
    if start is not None:
        spans.append((start, len(mask)))
    return spans


class StormKind(StrEnum):
    """Why a saturated gate kept a clip; the value is the clip's reason."""

    spike = "storm spike"  # a burst well above the storm's baseline
    sample = "storm sample"  # no clip for a while: the last moments anyway


@dataclass(frozen=True)
class MotionEvent:
    start: float  # wall clock (epoch s) of the first active frame
    end: float  # wall clock of the last active frame
    active_s: float  # time covered by active frames
    peak_area: float
    capped: bool  # closed at the length cap while motion went on
    storm: StormKind | None = None  # kept by storm mode (the gate was saturated)

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end - self.start)


class _Phase(StrEnum):
    idle = "idle"
    candidate = "candidate"  # active frames seen, not yet min_motion_s of them
    event = "event"
    saturated = "saturated"  # after a capped event: wait for quiet (storm mode)
    spike_candidate = "spike_candidate"  # saturated, spike frames seen, not yet enough
    spike_event = "spike_event"  # saturated, a spike event open (capped at 30 s)


_STORM_PHASES = (_Phase.saturated, _Phase.spike_candidate, _Phase.spike_event)


@dataclass(frozen=True)
class StormReport:
    """The storm's changed area over the last `STORM_BASELINE_S` (fractions of the frame)."""

    median: float  # the baseline
    p90: float
    threshold: float  # a frame from this area up to max_area is a spike
    spikes: int  # spike events in the last hour (the limit is STORM_SPIKES_PER_HOUR)


@dataclass
class _Track:
    start: float
    last_active: float
    active_s: float = 0.0
    peak_area: float = 0.0


@dataclass
class MotionDetector:
    """Turns per-frame changed areas into events. Pure: feed it areas and times.

    `spike_times` holds when the last hour's spike events opened; pass the same deque to
    each new detector of a camera so the hourly limit holds across reconnects.
    """

    settings: MotionSettings
    max_event_s: float
    spike_times: deque[float] = field(default_factory=deque)
    frames: int = 0
    active_frames: int = 0
    light_frames: int = 0
    _phase: _Phase = _Phase.idle
    _track: _Track | None = None
    _last_active: float = field(default=0.0)
    _recent: deque[tuple[float, float]] = field(default_factory=deque)  # (at, area)
    _last_clip: float = 0.0  # the last event closed (storm samples count from it)
    _next_report: float = 0.0
    _report: StormReport | None = None

    @property
    def busy(self) -> bool:
        """An event is open (or about to be): its clip is not decided yet."""
        return self._phase in (_Phase.candidate, _Phase.event, _Phase.spike_event)

    @property
    def saturated(self) -> bool:
        """Storm mode: a capped event and no quiet since."""
        return self._phase in _STORM_PHASES

    def storm_report(self) -> StormReport | None:
        """Once a minute while saturated: the baseline's statistics (then None until the
        next minute)."""
        report, self._report = self._report, None
        return report

    @property
    def open_since(self) -> float | None:
        return self._track.start if self._track is not None else None

    def feed(self, area: float, at: float) -> MotionEvent | None:
        """One difference frame's changed area at wall time `at`; a closed event or None."""
        self.frames += 1
        settings = self.settings
        if area > settings.max_area:
            self.light_frames += 1
            active = False
        else:
            active = area >= settings.min_area
        if active:
            self.active_frames += 1
        step = 1 / settings.fps
        recent = self._recent
        recent.append((at, area))
        while recent and recent[0][0] <= at - STORM_BASELINE_S:
            recent.popleft()

        if self._phase in _STORM_PHASES:
            return self._feed_storm(area, at, active, step)

        if self._phase is _Phase.idle:
            if active:
                self._track = _Track(start=at, last_active=at, active_s=step, peak_area=area)
                self._phase = _Phase.candidate
                self._promote()
            return None

        track = self._track
        assert track is not None
        if active:
            track.last_active = at
            track.active_s += step
            track.peak_area = max(track.peak_area, area)
            if self._phase is _Phase.candidate:
                self._promote()
                return None
            if at - track.start >= self.max_event_s:
                self._saturate(at, last_active=at)
                return self._close(capped=True)
            return None
        if at - track.last_active >= settings.gap_s:
            if self._phase is _Phase.candidate:
                self._phase, self._track = _Phase.idle, None  # a blip: never an event
                return None
            self._phase = _Phase.idle
            return self._close(capped=False)
        if self._phase is _Phase.event and at - track.start >= self.max_event_s:
            self._saturate(at, last_active=track.last_active)
            return self._close(capped=True)
        return None

    def _saturate(self, at: float, *, last_active: float) -> None:
        """Into storm mode (an event just closed at its cap, or a spike event did)."""
        if self._phase not in _STORM_PHASES:
            self._next_report = at  # the baseline at once, then every minute
        self._phase, self._last_active, self._last_clip = _Phase.saturated, last_active, at

    def _feed_storm(self, area: float, at: float, active: bool, step: float) -> MotionEvent | None:
        """Saturated: spikes over the baseline, a sample now and then, quiet ends it."""
        settings = self.settings
        if self._phase is _Phase.spike_event:  # an ordinary event, capped at 30 s
            track = self._track
            assert track is not None
            if active:
                track.last_active = self._last_active = at
                track.active_s += step
                track.peak_area = max(track.peak_area, area)
                if at - track.start >= STORM_SPIKE_EVENT_S:
                    self._saturate(at, last_active=at)
                    return self._close(capped=True, storm=StormKind.spike)
                return None
            if at - track.last_active >= settings.gap_s:  # quiet: the storm is over
                self._phase, self._last_clip = _Phase.idle, at
                return self._close(capped=False, storm=StormKind.spike)
            if at - track.start >= STORM_SPIKE_EVENT_S:
                self._saturate(at, last_active=track.last_active)
                return self._close(capped=True, storm=StormKind.spike)
            return None

        if active:
            self._last_active = at
        elif at - self._last_active >= settings.gap_s:
            self._phase, self._track = _Phase.idle, None  # quiet: the storm is over
            return None

        spikes = self.spike_times
        while spikes and spikes[0] <= at - STORM_SPIKE_WINDOW_S:
            spikes.popleft()
        report = at >= self._next_report
        if self._phase is _Phase.spike_candidate or len(spikes) < STORM_SPIKES_PER_HOUR or report:
            areas = sorted(value for _, value in self._recent)
            baseline = _quantile(areas, 0.5)
            threshold = max(settings.min_area, STORM_SPIKE_FACTOR * baseline)
            if report:
                self._next_report = at + STORM_REPORT_EVERY_S
                self._report = StormReport(
                    median=baseline,
                    p90=_quantile(areas, 0.9),
                    threshold=threshold,
                    spikes=len(spikes),
                )
            spike = threshold <= area <= settings.max_area
            track = self._track
            if self._phase is _Phase.spike_candidate:
                assert track is not None
                if spike:
                    track.last_active = at
                    track.active_s += step
                    track.peak_area = max(track.peak_area, area)
                elif at - track.last_active >= settings.gap_s:
                    self._phase, self._track = _Phase.saturated, None  # a flicker of rain
            elif spike and len(spikes) < STORM_SPIKES_PER_HOUR:
                track = _Track(start=at, last_active=at, active_s=step, peak_area=area)
                self._track = track
                self._phase = _Phase.spike_candidate
            if (
                self._phase is _Phase.spike_candidate
                and track is not None
                and track.active_s >= STORM_SPIKE_MIN_S - 1e-9
            ):
                self._phase = _Phase.spike_event
                spikes.append(at)
                return None

        if at - self._last_clip >= STORM_SAMPLE_AFTER_S:  # nothing kept for 10 minutes
            self._last_clip = at
            return self._sample(at, step)
        return None

    def _sample(self, at: float, step: float) -> MotionEvent:
        """The last `STORM_SAMPLE_S` as an event (the ring still holds them)."""
        settings = self.settings
        since = at - STORM_SAMPLE_S
        moving = [
            area
            for when, area in self._recent
            if when > since and settings.min_area <= area <= settings.max_area
        ]
        return MotionEvent(
            start=since,
            end=at,
            active_s=round(len(moving) * step, 2),
            peak_area=round(max(moving, default=0.0), 4),
            capped=False,
            storm=StormKind.sample,
        )

    def _promote(self) -> None:
        """A candidate with `min_motion_s` of active frames becomes an event."""
        track = self._track
        assert track is not None
        if track.active_s >= self.settings.min_motion_s - 1e-9:
            self._phase = _Phase.event

    def _close(self, *, capped: bool, storm: StormKind | None = None) -> MotionEvent:
        track = self._track
        assert track is not None
        self._track = None
        return MotionEvent(
            start=track.start,
            end=track.last_active,
            active_s=round(track.active_s, 2),
            peak_area=round(track.peak_area, 4),
            capped=capped,
            storm=storm,
        )

    def flush(self) -> MotionEvent | None:
        """The stream ended: close an open event (a candidate is dropped)."""
        phase, self._phase = self._phase, _Phase.idle
        if phase is _Phase.event:
            return self._close(capped=False)
        if phase is _Phase.spike_event:
            return self._close(capped=False, storm=StormKind.spike)
        self._track = None
        return None


def _quantile(ordered: list[float], q: float) -> float:
    """The `q` quantile of sorted values (nearest rank; 0 for none)."""
    if not ordered:
        return 0.0
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]
