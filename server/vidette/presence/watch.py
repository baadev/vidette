"""One presence watch, as pure logic (ADR-0051): where the person is, when they left,
which kept clip of their stay is judged.

"The same person" here is only a person box at about the same place as the last one:
centres close for the box's size, sizes alike (the same distance from the camera). Never
anything about how anyone looks (ADR-0014): two people in turn at one spot are one stay,
and that is said as "a person", never "the same person". Any person elsewhere in the
picture does not count, so passers-by never chain into one long stay.

Boxes are (x, y, width, height) as fractions of the upright picture, as everywhere in
the pre-filter (vidette.triage.track).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from vidette.triage.rules import same_spot

Box = tuple[float, float, float, float]

ACROSS = 1.5  # one place: centres at most this many box widths apart across...
DOWN = 0.75  # ...and this many box heights up or down (of the larger box)
SIZE = 3.0  # and areas within this factor
CROP_TIMES = 3.0  # the detector looks at a square this many times the person's larger side
CROP_MIN = 0.2  # and at least this share of the picture's shorter side
LEASE_LOOKS = 2  # the collector's lease runs this many looks ahead of the last one
LEASE_SLACK_S = 5.0

Outcome = Literal["seen", "empty", "ended"]
EndReason = Literal["left", "limit", "no_picture", "stopped"]


@dataclass(frozen=True)
class WatchSettings:
    """`presence` in the config, in seconds (vidette.core.config.PresenceConfig)."""

    every_s: float = 15.0  # a look at the place this often
    empty_looks: int = 3  # the stay ends after this many looks in a row without them
    max_watch_s: float = 1200.0  # a watch never runs longer
    judge_after_s: float = 60.0  # a stay this long is judged
    rejudge_every_s: float = 300.0  # at most one judged clip of a stay this often
    min_score: float = 0.35  # the detector's person score that counts at the place
    chunk_s: float = 60.0  # the collector keeps the stay in clips this long


def centre(box: Box) -> tuple[float, float]:
    return box[0] + box[2] / 2, box[1] + box[3] / 2


def same_place(a: Box, b: Box) -> bool:
    """Two person boxes at about one place: centres within ACROSS widths across and DOWN
    heights up or down (the larger box's), areas within SIZE of each other."""
    ax, ay = centre(a)
    bx, by = centre(b)
    if abs(ax - bx) > ACROSS * max(a[2], b[2]) or abs(ay - by) > DOWN * max(a[3], b[3]):
        return False
    areas = (a[2] * a[3], b[2] * b[3])
    return max(areas) / max(min(areas), 1e-9) <= SIZE


def search_crop(anchor: Box, width_px: int, height_px: int) -> Box:
    """The part of the upright picture the detector is shown: a square (in pixels)
    CROP_TIMES the person's larger side around them, at least CROP_MIN of the shorter
    side, inside the picture. A far figure at night fills too little of the whole
    picture for the detector (15.12: 0.11 to 0.22 on the whole picture, 0.65 to 0.86 on
    such a square)."""
    width_px, height_px = max(1, width_px), max(1, height_px)
    shorter = min(width_px, height_px)
    larger_side = max(anchor[2] * width_px, anchor[3] * height_px)
    side = min(max(CROP_TIMES * larger_side, CROP_MIN * shorter), shorter)
    cw, ch = side / width_px, side / height_px
    cx, cy = centre(anchor)
    left = min(max(0.0, cx - cw / 2), 1.0 - cw)
    top = min(max(0.0, cy - ch / 2), 1.0 - ch)
    return round(left, 4), round(top, 4), round(cw, 4), round(ch, 4)


def to_picture(crop: Box, box: Box) -> Box:
    """A box found in `crop` as a box of the whole picture."""
    x, y, w, h = crop
    return x + box[0] * w, y + box[1] * h, box[2] * w, box[3] * h


def best_match(
    anchor: Box,
    people: Sequence[tuple[float, Box]],
    *,
    min_score: float,
    already: Sequence[Box] = (),
) -> Box | None:
    """The person box at the anchor's place (score at least `min_score`, not a shape that
    was there before the person came), the nearest one when several are; None."""
    found = [
        box
        for score, box in people
        if score >= min_score
        and same_place(anchor, box)
        and not any(same_spot(box, shape) for shape in already)
    ]
    if not found:
        return None
    ax, ay = centre(anchor)
    return min(found, key=lambda b: (centre(b)[0] - ax) ** 2 + (centre(b)[1] - ay) ** 2)


def stay_id(camera: str, first_seen: float) -> str:
    return f"{camera}-{datetime.fromtimestamp(first_seen):%Y%m%d-%H%M%S}"


@dataclass
class Watch:
    """The looks at one place after a clip with a person, and the stay they found."""

    camera: str
    anchor: Box  # where the person was last seen
    first_seen: float  # the clip's first sighting of them (epoch seconds)
    last_seen: float  # the latest moment they were at the place
    started: float  # when the watch began
    since: float  # the collector keeps from here: the end of the clip that started it
    rotation: int = 0  # the camera's (clockwise degrees): the ring holds it as recorded
    size: tuple[int, int] = (0, 0)  # the upright picture in pixels
    already: list[Box] = field(default_factory=list)  # person-like shapes there before
    looks: int = 0
    seen: int = 0
    empties: int = 0
    blind: int = 0  # looks in a row with no picture from the ring
    ended: EndReason | None = None
    ended_at: float | None = None
    judged: list[float] = field(default_factory=list)  # ends of the kept clips judged
    path: list[tuple[float, Box]] = field(default_factory=list)  # where they were, when

    @property
    def stay(self) -> str:
        return stay_id(self.camera, self.first_seen)

    @property
    def established(self) -> bool:
        """A look found the person still at the place: a stay, not a passer-by."""
        return self.seen > 0

    @property
    def stay_s(self) -> float:
        return max(0.0, self.last_seen - self.first_seen)

    def look(
        self, at: float, people: Sequence[tuple[float, Box]] | None, settings: WatchSettings
    ) -> Outcome:
        """One look at the place at `at`: `people` are the detector's person boxes in the
        whole picture with their scores, None when the ring gave no picture."""
        if self.ended is not None:
            return "ended"
        self.looks += 1
        match = (
            None
            if people is None
            else best_match(self.anchor, people, min_score=settings.min_score, already=self.already)
        )
        outcome: Outcome
        if match is not None:
            self.anchor = match
            self.last_seen = max(self.last_seen, at)
            self.seen += 1
            self.empties = self.blind = 0
            self.path.append((at, match))
            outcome = "seen"
        else:
            self.empties += 1
            self.blind = self.blind + 1 if people is None else 0
            outcome = "empty"
        if self.empties >= settings.empty_looks:
            self.end("no_picture" if self.blind >= settings.empty_looks else "left", at)
            return "ended"
        if at - self.started >= settings.max_watch_s:
            self.end("limit", at)
            return "ended"
        return outcome

    def end(self, why: EndReason, at: float) -> None:
        if self.ended is None:
            self.ended, self.ended_at = why, at

    def keep_until(self, now: float, settings: WatchSettings) -> float:
        """The collector's lease: a couple of looks ahead while the watch goes on; once it
        ended, a look's time after the last sighting (when they were found gone), or now
        when it stopped with the person still there."""
        if self.ended is None:
            return now + LEASE_LOOKS * settings.every_s + LEASE_SLACK_S
        if self.ended in ("limit", "stopped"):
            return self.ended_at if self.ended_at is not None else now
        return min(now, self.last_seen + settings.every_s)

    def wants_judge(self, start: float, end: float, settings: WatchSettings) -> bool:
        """Whether the kept clip [start, end] of this stay is judged: the stay has lasted
        `judge_after` by now, the person was at the place during it, and no clip of the
        stay was judged less than `rejudge_every` before it ended."""
        if not self.established or self.stay_s < settings.judge_after_s:
            return False
        if self.last_seen < start - settings.every_s or self.first_seen > end:
            return False
        return not (self.judged and end - self.judged[-1] < settings.rejudge_every_s)

    def boxes(self, start: float, end: float) -> list[Box]:
        """Where the person was between `start` and `end` (the last place when no look
        fell in it)."""
        inside = [box for at, box in self.path if start <= at <= end]
        return inside or [self.anchor]

    def minutes(self, until: float) -> float:
        """How long they had stood by `until` (the end of a kept clip), in minutes."""
        return max(0.0, min(until, self.last_seen) - self.first_seen) / 60.0
