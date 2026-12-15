"""A recent picture of a camera out of its ring (ADR-0051), read-only.

The continuous collector writes the ring in ~60 s Matroska segments, the newest one
still open, flushed in half-second clusters (vidette.collect.continuous), so it can be
read while it grows. Measured on a test deployment (street, 4K H.265 at 25 fps, a key
frame every 1.9 s, a RAM disk): a frame 1 s behind the open segment's last write took
0.2 to 0.4 s to decode and was 1.4 to 2.9 s old when asked for; a segment's start is
its name's (to the second), within about a second of the camera's on-screen clock.

The ring holds the stream as the camera sends it: the camera's rotation (the clip's
sidecar says it) is applied here. Nothing is written to the ring; the collector owns it
and may trim a segment while it is read (the read then fails and the look counts as
having no picture).
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from vidette.collect.ring import name_time
from vidette.ffmpeg import MediaToolError, extract_frame_at

BEHIND_S = 1.0  # read this far behind the open segment's last write (clusters, a frame)
MIN_WRITTEN_S = 2.5  # a segment with less than this written: the one before it is read
STALE_S = 15.0  # a ring not written for this long has no recent picture (stream down)


@dataclass(frozen=True)
class RingFrame:
    path: Path
    at: float  # the frame's moment, epoch seconds (its segment's start + its offset)


@dataclass(frozen=True)
class _Segment:
    path: Path
    start: float  # by its name
    written_until: float  # its last write (mtime)


def _segments(rings: Sequence[Path]) -> list[_Segment]:
    """Every segment of every ring folder given, oldest first."""
    found: list[_Segment] = []
    for ring in rings:
        with contextlib.suppress(OSError):
            for path in ring.iterdir():
                start = name_time(path.name)
                if start is None:
                    continue
                with contextlib.suppress(OSError):
                    found.append(_Segment(path, start, path.stat().st_mtime))
    return sorted(found, key=lambda s: s.start)


async def latest_frame(
    rings: Sequence[Path],
    out: Path,
    *,
    now: float,
    rotation: int = 0,
    crop: tuple[float, float, float, float] | None = None,
    max_side: int = 640,
) -> RingFrame | None:
    """The newest picture the ring holds (about BEHIND_S behind its last write), cut to
    `crop` of the upright picture; None when the ring is missing, not written for
    STALE_S, or the frame does not decode."""
    segments = _segments(rings)
    if not segments or now - segments[-1].written_until > STALE_S:
        return None
    newest = segments[-1]
    candidates = [newest]
    if newest.written_until - newest.start < MIN_WRITTEN_S and len(segments) > 1:
        candidates = [segments[-2], newest]
    for segment in reversed(candidates):
        offset = segment.written_until - segment.start - BEHIND_S
        if offset < 0:
            continue
        frame = await _frame(segment, offset, out, rotation=rotation, crop=crop, max_side=max_side)
        if frame is not None:
            return frame
    return None


async def frame_at(
    rings: Sequence[Path],
    at: float,
    out: Path,
    *,
    rotation: int = 0,
    crop: tuple[float, float, float, float] | None = None,
    max_side: int = 640,
) -> RingFrame | None:
    """The picture at `at` (epoch seconds) if the ring still holds it; None otherwise."""
    segments = [s for s in _segments(rings) if s.start <= at <= s.written_until]
    if not segments:
        return None
    segment = segments[-1]
    return await _frame(
        segment, at - segment.start, out, rotation=rotation, crop=crop, max_side=max_side
    )


async def _frame(
    segment: _Segment,
    offset: float,
    out: Path,
    *,
    rotation: int,
    crop: tuple[float, float, float, float] | None,
    max_side: int,
) -> RingFrame | None:
    try:
        frame = await extract_frame_at(
            segment.path, max(0.0, offset), out, max_side=max_side, rotation=rotation, crop=crop
        )
    except (MediaToolError, OSError):
        return None
    return RingFrame(frame.path, segment.start + frame.at_s)
