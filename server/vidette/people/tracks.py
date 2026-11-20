"""Person tracks in one clip, and which track a face belongs to (ADR-0034).

The person detector (the pre-filter's, vidette.triage) says where people are in frames
over the clip: `Sighting`s, each a time and a box in fractions of the upright frame. Here
they are linked into **tracks**, one per person as long as they can be told apart, and a
face found by the face check at some moment is put on the track whose box holds it then.

The face check (vidette.people.check) then treats a track as one person: a face on it
that is recognised as someone enrolled makes every other face on it that person, small
and blurred ones included; a track with no recognised face is one person who is not
known. A face that is on no track, or could be on two, is grouped as before (by likeness
or by where it is from one frame to the next): it is never assumed to be anyone.

Linking is conservative, because a track that jumps from one person to another would
hand a stranger's faces to someone in the household:

- a person moves at most `SPEED` of their own heights a second (plus `REACH` for the
  detector's jitter), and may go unseen for `TRACK_GAP_S`; one who stays in the same
  place (boxes overlapping `STILL_IOU`) may go unseen for `STILL_GAP_S`;
- a box continues the track it is clearly closest to (the next track at least
  `AMBIGUOUS` times and `AMBIGUOUS_ABS` farther); a track no box continues is a person
  the detector missed for a moment. When a box could continue two tracks about equally,
  or two boxes continue one track, those tracks stop there and new ones start: two
  people crossing become four tracks, never two swapped ones;
- two boxes at one moment that share most of the smaller one are one person seen twice.

A face is on a track when its centre lies in the upper part of the person's box at that
moment (interpolated between the detector's frames) and is not larger than a person's
face can be; inside two people's boxes about equally, it is on neither.

Pure functions, no models: unit tested on synthetic boxes.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from vidette.triage.track import Box, Sighting

TRACK_GAP_S = 2.5  # a moving person may go unseen by the detector this long
STILL_GAP_S = 15.0  # ...and one who stays in the same place this long
STILL_IOU = 0.5  # "the same place": boxes overlapping this much
SPEED = 1.5  # how far a person moves in a second, in their own heights (generous)
REACH = 0.6  # plus this much at any gap: the detector's boxes jitter
AMBIGUOUS = 1.5  # a second candidate within this ratio of the best: cannot tell
AMBIGUOUS_ABS = 0.1  # ...or within this many heights of it
SAME_BOX = 0.7  # two boxes at one moment sharing this much of the smaller: one person
FACE_REACH_S = 0.75  # a face this far in time from a track's nearest box, at most
HEAD_TOP = 0.1  # a face's centre lies from this much above the box's top...
HEAD_BOTTOM = 0.65  # ...down to this much of its height
SIDE = 0.15  # and within the box's width widened by this much each side
MAX_FACE = 0.6  # a face taller than this share of the person's box is not theirs
FIT_MARGIN = 0.35  # a face inside two boxes must fit one this much better


@dataclass(frozen=True)
class PersonTrack:
    """One person the detector followed through the clip: their boxes in time order."""

    id: int  # 1-based in the clip
    points: tuple[Sighting, ...]

    @property
    def start(self) -> float:
        return self.points[0].t

    @property
    def end(self) -> float:
        return self.points[-1].t

    def box_at(self, t: float) -> Box | None:
        """Where this person is at `t`: a box of the detector's when one is that close,
        else between the two around it (when the gap between them is one the track was
        allowed to bridge), else nothing."""
        points = self.points
        before = next((p for p in reversed(points) if p.t <= t), None)
        after = next((p for p in points if p.t >= t), None)
        if before is not None and after is not None and before is not after:
            gap = after.t - before.t
            if gap <= TRACK_GAP_S or iou(before.box, after.box) >= STILL_IOU:
                share = (t - before.t) / gap if gap > 0 else 0.0
                return _between(before.box, after.box, share)
        nearest = min(
            (p for p in (before, after) if p is not None),
            key=lambda p: abs(p.t - t),
            default=None,
        )
        if nearest is None or abs(nearest.t - t) > FACE_REACH_S:
            return None
        return nearest.box


def _between(a: Box, b: Box, share: float) -> Box:
    return (
        a[0] + (b[0] - a[0]) * share,
        a[1] + (b[1] - a[1]) * share,
        a[2] + (b[2] - a[2]) * share,
        a[3] + (b[3] - a[3]) * share,
    )


def iou(a: Box, b: Box) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _share_of_smaller(a: Box, b: Box) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    smaller = min(aw * ah, bw * bh)
    return ix * iy / smaller if smaller > 0 else 0.0


def _distance(a: Sighting, b: Sighting) -> float:
    """How far apart two boxes' centres are, in the people's mean height."""
    (ax, ay), (bx, by) = a.centre, b.centre
    height = max((a.box[3] + b.box[3]) / 2, 1e-6)
    return float(((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5) / height


def _one_each(boxes: Iterable[Sighting]) -> list[Sighting]:
    """The boxes of one moment with the second box of anyone seen twice dropped."""
    kept: list[Sighting] = []
    for box in sorted(boxes, key=lambda s: -s.score):
        if all(_share_of_smaller(box.box, other.box) < SAME_BOX for other in kept):
            kept.append(box)
    return kept


@dataclass
class _Building:
    points: list[Sighting] = field(default_factory=list)

    @property
    def last(self) -> Sighting:
        return self.points[-1]


def _cost(track: _Building, box: Sighting) -> float | None:
    """How far `box` is from where the track's person was, when it can be them at all."""
    last = track.last
    gap = box.t - last.t
    if gap <= 0:
        return None
    distance = _distance(last, box)
    if gap <= TRACK_GAP_S and distance <= REACH + SPEED * gap:
        return distance
    if gap <= STILL_GAP_S and iou(last.box, box.box) >= STILL_IOU:
        return distance
    return None


def _clear(costs: list[tuple[float, int]]) -> bool:
    """Whether the best of these candidates is clearly better than the next one."""
    if len(costs) < 2:
        return True
    ordered = sorted(costs)
    best, second = ordered[0][0], ordered[1][0]
    return second >= best * AMBIGUOUS and second - best >= AMBIGUOUS_ABS


def link(sightings: Sequence[Sighting]) -> list[PersonTrack]:
    """The detector's person boxes over a clip linked into one track per person, as far
    as they can be told apart (see the module docstring)."""
    moments: dict[float, list[Sighting]] = {}
    for sighting in sightings:
        moments.setdefault(round(sighting.t, 3), []).append(sighting)
    active: list[_Building] = []
    done: list[_Building] = []
    for t in sorted(moments):
        boxes = _one_each(moments[t])
        still = [b for b in active if t - b.last.t <= STILL_GAP_S]
        done += [b for b in active if t - b.last.t > STILL_GAP_S]
        active = still
        by_box: dict[int, list[tuple[float, int]]] = {i: [] for i in range(len(boxes))}
        for j, track in enumerate(active):
            for i, box in enumerate(boxes):
                cost = _cost(track, box)
                if cost is not None:
                    by_box[i].append((cost, j))
        # each box goes to the track it clearly continues; a box two tracks could continue
        # goes to neither and stops both, and so does a track two boxes clearly continue
        owned: dict[int, list[int]] = {}
        ended: set[int] = set()
        for i, options in by_box.items():
            if not options:
                continue
            if _clear(options):
                owned.setdefault(min(options)[1], []).append(i)
            else:
                ended.update(j for _cost, j in options)
        taken: set[int] = set()
        for j, mine in owned.items():
            if len(mine) == 1 and j not in ended:
                active[j].points.append(boxes[mine[0]])
                taken.add(mine[0])
            else:
                ended.add(j)
        done += [active[j] for j in sorted(ended)]
        active = [b for j, b in enumerate(active) if j not in ended]
        active += [_Building([box]) for i, box in enumerate(boxes) if i not in taken]
    built = sorted(done + active, key=lambda b: (b.points[0].t, b.points[0].box))
    return [PersonTrack(n, tuple(b.points)) for n, b in enumerate(built, start=1)]


def track_of(
    centre: tuple[float, float], height: float, t: float, tracks: Sequence[PersonTrack]
) -> int | None:
    """The track a face belongs to: its centre and height in fractions of the frame, at
    `t` seconds into the clip. None when no person's box holds it then, or when two do
    about equally (two people close together: it could be either's)."""
    cx, cy = centre
    fits: list[tuple[float, int]] = []
    for track in tracks:
        box = track.box_at(t)
        if box is None:
            continue
        x, y, w, h = box
        if w <= 0 or h <= 0 or height > MAX_FACE * h:
            continue
        if not x - SIDE * w <= cx <= x + w + SIDE * w:
            continue
        if not y - HEAD_TOP * h <= cy <= y + HEAD_BOTTOM * h:
            continue
        fit = abs(cx - (x + w / 2)) / w + abs(cy - (y + 0.12 * h)) / h
        fits.append((fit, track.id))
    if not fits:
        return None
    fits.sort()
    if len(fits) > 1 and fits[1][0] - fits[0][0] < FIT_MARGIN:
        return None
    return fits[0][1]
