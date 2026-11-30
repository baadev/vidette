"""The part of a recording an alert is about (docs/telegram.md#the-clip).

A recording is often one or two minutes; the person in it is there for a few seconds. The
clip under an alert is cut to them: from `clip_pad` before the person or the subject is
first seen to `clip_pad` after the last time, at most `clip_max`, always holding the frame
the judge said shows what the alert is about. Where the times come from, surest first:

- the detector's sightings (the dense track of a long clip, else the pre-filter's), the
  judge's first person frame (`person_at_s`) and its subject frames (`subject_at_s`);
- else a short window around the judge's best frame (the album's first frame, else the
  last judged frame);
- else the first `clip_max` seconds. Never the whole recording by default: that one stays
  on the event and is sent on request (the alert's 🎞 button).

Cut with a stream copy from the key frame at or before the start (cameras send one every
1 to 4 s: the cut takes a fraction of a second); when that key frame is more than
`KEY_SLACK_S` before, the excerpt is re-encoded fast instead. Excerpts are files next to
the media, shared by every recipient of one alert, removed after `KEEP_S`.

A clip under review (/label, docs/label.md) is always re-encoded (`small_excerpt`): H.264
at most 720 pixels on the short side, upright, whatever the camera sent (a 4K H.265
stream copy is tens of megabytes and some phones will not play it inline), with the
camera's sound when it recorded any (ADR-0046).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from vidette.db import EventRow
from vidette.ffmpeg import MediaToolError, binary, packets, probe, run
from vidette.telegram.routing import alerting_verdict
from vidette.triage.track import stored_sightings

Why = Literal["person", "frame", "head"]
KEY_SLACK_S = 4.0  # copy from a key frame at most this far before the start
FRAME_WINDOW_S = 10.0  # around the judge's best frame when nothing else is known
KEEP_S = 3 * 86400.0  # excerpts are removed after this long
EXCERPTS = "excerpts"  # the folder under the media directory


@dataclass(frozen=True)
class Span:
    start: float  # seconds into the recording
    end: float
    why: Why  # what it was found from

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Excerpt:
    path: Path
    start: float  # where the file really starts in the recording (a key frame)
    end: float
    duration: float  # the whole recording's
    why: Why

    def record(self) -> dict[str, Any]:
        """As kept on the alert message (`excerpt`): what part of how much was sent."""
        return {
            "from": round(self.start, 1), "to": round(self.end, 1),
            "of": round(self.duration, 1), "why": self.why,
        }  # fmt: skip


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def moments(row: EventRow) -> tuple[list[float], float | None]:
    """The times the person or the subject was seen (seconds into the recording) and the
    one the alert is about: the judge's last subject frame, else its first person frame,
    else the last sighting."""
    verdict = alerting_verdict(row.intent, row.policy)
    subject = [
        float(t) for t in verdict.get("subject_at_s") or [] if isinstance(t, int | float)
    ]
    person = _number(verdict.get("person_at_s"))
    points = sorted(
        {s.t for s in stored_sightings(row.intent)} | set(subject)
        | ({person} if person is not None else set())
    )  # fmt: skip
    focus = max(subject) if subject else person
    if focus is None and points:
        focus = points[-1]
    return points, focus


def best_frame(row: EventRow) -> float | None:
    """The judge's best frame: the album's first (a face or the subject), else the last
    frame it judged."""
    intent = row.intent or {}
    for key in ("album", "frames"):
        frames = [
            float(f["t"]) for f in intent.get(key) or []
            if isinstance(f, Mapping) and isinstance(f.get("t"), int | float)
        ]  # fmt: skip
        if frames:
            return frames[0] if key == "album" else frames[-1]
    return None


def _fit(start: float, end: float, duration: float) -> tuple[float, float]:
    """The window moved (not shrunk) to lie inside the recording where it can."""
    if start < 0:
        start, end = 0.0, end - start
    if end > duration:
        start, end = max(0.0, start - (end - duration)), duration
    return start, min(end, duration)


def span_for(row: EventRow, *, duration: float, pad: float, longest: float) -> Span | None:
    """The part of the recording to send (module docstring); None when the whole one is
    no longer than `longest` (or `longest` is 0: cutting is off)."""
    if longest <= 0 or duration <= longest + 0.5:
        return None
    points, focus = moments(row)
    points = [p for p in points if 0 <= p <= duration]
    why: Why = "person"
    if points and focus is not None:
        start, end = points[0] - pad, points[-1] + pad
        if end - start > longest:
            # the window of `longest` that holds the moment the alert is about and the
            # most sightings; on a tie, the one centred nearest that moment
            options = [p - pad for p in points] + [p + pad - longest for p in points]
            options.append(focus - longest / 2)
            best: tuple[int, float, float] | None = None
            for option in options:
                low, high = _fit(option, option + longest, duration)
                if not low <= focus <= high:
                    continue
                count = sum(1 for p in points if low <= p <= high)
                key = (count, -abs((low + high) / 2 - focus), low)
                if best is None or key[:2] > best[:2]:
                    best = key
            start = best[2] if best is not None else focus - longest / 2
            end = start + longest
    else:
        frame = best_frame(row)
        if frame is not None:
            half = min(longest, FRAME_WINDOW_S) / 2
            start, end, why = frame - half, frame + half, "frame"
        else:
            start, end, why = 0.0, longest, "head"
    start, end = _fit(start, end, duration)
    if end - start >= duration - 0.5:
        return None
    return Span(round(start, 2), round(end, 2), why)


async def cut(src: Path, dst: Path, start: float, end: float) -> float:
    """`src` from `start` to `end` (seconds into it) as a fast-start MP4; returns where
    the file really starts. Stream copy from the key frame at or before `start` when it is
    at most KEY_SLACK_S earlier, else a fast re-encode from `start` exactly. Written to a
    temporary name and renamed."""
    found = await packets(src)
    base = found.times[0] if found.times else 0.0
    keys = [t - base for t, key in zip(found.times, found.keys, strict=True) if key]
    key = max((k for k in keys if k <= start + 0.05), default=None)
    info = await probe(src)
    tmp = dst.with_name(dst.name + ".tmp")
    head = [binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    tail = ["-map", "0:v:0", "-map", "0:a?", "-movflags", "+faststart", "-f", "mp4", str(tmp)]
    attempts: list[tuple[float, list[str]]] = []
    if key is not None and start - key <= KEY_SLACK_S:
        tag = ["-tag:v", "hvc1"] if info.codec in ("hevc", "h265") else []
        attempts.append((max(0.0, key), ["-c", "copy", *tag, "-avoid_negative_ts", "make_zero"]))
    attempts.append(
        (start, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
                 "-c:a", "aac"])
    )  # fmt: skip
    stderr = ""
    for begin, codec in attempts:
        rc, _, stderr = await run(
            [*head, "-ss", f"{begin:.3f}", "-i", str(src), "-t", f"{end - begin:.3f}",
             *codec, *tail],
            timeout=120,
        )  # fmt: skip
        if rc == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(dst)
            return begin
        tmp.unlink(missing_ok=True)
    raise MediaToolError(f"cannot cut {src.name} at {start:.1f} s: {stderr.strip()[-200:]}")


@dataclass(frozen=True)
class Small:
    path: Path
    width: int | None
    height: int | None
    duration: float
    start: float  # seconds into the recording
    end: float
    of: float  # the whole recording's length


SMALL_SIDE = 720  # the short side of a review clip, at most
SMALL_MAX_S = 15.0  # a review clip is at most this long


def head_span(duration: float, longest: float) -> Span | None:
    """Without anything known about the clip: its first `longest` seconds (None: all)."""
    if longest <= 0 or duration <= longest + 0.5:
        return None
    return Span(0.0, round(longest, 2), "head")


async def small_excerpt(
    clip: Path,
    folder: Path,
    *,
    name: str,
    row: EventRow | None,
    pad: float,
    longest: float,
    side: int = SMALL_SIDE,
) -> Small:
    """The part of `clip` around its moment (`span_for` when the event is known, else
    the head) as a small H.264 MP4 in `folder` (cached by `name` and the span): the
    short side at most `side`, with the camera's sound when it has one (ADR-0046),
    turned upright by its display rotation. Raises MediaToolError."""
    info = await probe(clip)
    longest = min(longest, SMALL_MAX_S) if longest > 0 else SMALL_MAX_S
    span = (
        span_for(row, duration=info.duration_s, pad=pad, longest=longest)
        if row is not None
        else head_span(info.duration_s, longest)
    )
    if span is None and info.duration_s > longest + 0.5:
        span = head_span(info.duration_s, longest)
    start, end = (0.0, info.duration_s) if span is None else (span.start, span.end)
    folder.mkdir(parents=True, exist_ok=True)
    prune(folder)
    dst = folder / f"{name}-{start:.1f}-{end:.1f}-{side}.mp4"
    if not dst.is_file():
        tmp = dst.with_name(dst.name + ".tmp")
        scale = (
            f"scale=w='if(lte(iw,ih),min(iw,{side}),-2)':"
            f"h='if(lte(iw,ih),-2,min(ih,{side}))'"
        )
        rc, _, stderr = await run(
            [binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-ss", f"{start:.3f}", "-i", str(clip), "-t", f"{max(0.5, end - start):.3f}",
             "-map", "0:v:0", "-map", "0:a:0?", "-vf", f"{scale},format=yuv420p",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "27",
             "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart",
             "-f", "mp4", str(tmp)],
            timeout=180,
        )  # fmt: skip
        if rc != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            raise MediaToolError(
                f"cannot make a review clip of {clip.name}: {stderr.strip()[-200:]}"
            )
        tmp.replace(dst)
    out = await probe(dst)
    return Small(dst, out.width, out.height, out.duration_s, start, end, info.duration_s)


def prune(folder: Path, *, now: float | None = None, keep_s: float = KEEP_S) -> int:
    """Remove excerpts older than `keep_s`; returns how many went."""
    now = time.time() if now is None else now
    gone = 0
    for path in folder.glob("*.mp4*"):
        with contextlib.suppress(OSError):
            if now - path.stat().st_mtime > keep_s:
                path.unlink()
                gone += 1
    return gone


async def excerpt(
    row: EventRow, clip: Path, folder: Path, *, pad: float, longest: float
) -> Excerpt | None:
    """The excerpt of `clip` an alert about `row` sends; None when the whole clip goes
    (short enough, cutting off). Raises MediaToolError when the clip cannot be read or
    cut: the caller sends the whole clip then."""
    if longest <= 0:
        return None
    info = await probe(clip)
    span = span_for(row, duration=info.duration_s, pad=pad, longest=longest)
    if span is None:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    prune(folder)
    dst = folder / f"{row.id}-{clip.stem}-{span.start:.1f}-{span.end:.1f}.mp4"
    start = span.start
    if not dst.is_file():
        start = await cut(clip, dst, span.start, span.end)
    return Excerpt(dst, start, span.end, info.duration_s, span.why)
