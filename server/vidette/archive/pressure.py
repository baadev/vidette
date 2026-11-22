"""When a clip folder needs the archive before the night (ADR-0039).

`vidette serve` looks at every folder the archive copies, once a minute, and an early run
is due when one of them

- holds `archive.early.high_water` (80 %) of its collector's `--max-size`;
- is on a disk with less than its collector's `--min-free` plus `disk_margin` free;
- lost a motion clip since the last run started (its collector's `not_kept_at`): the last
  resort, for a collector that does not say its cap.

The collector says its cap, floor and minimum age in its state file
(`.vidette/collect-state.json`, `limits`); the folder's size and its disk's free space are
measured here, so they are current, also right after a run made room. A collector from
before ADR-0039 does not say its cap: only the disk and lost clips can call a run for it.

What a pressure asks for, the folder down to `low_water` of its cap (`low_bytes`) and its
disk back to the floor plus twice the margin (`disk_target_bytes`), is measured again
after the copy and is what the run deletes at most then, only among clips with a verified
copy that nothing else keeps (engine.Archiver.make_room).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from vidette.archive.engine import Dataset, datasets
from vidette.collect.collector import collect_limits
from vidette.collect.disk import DEFAULT_MIN_FREE_BYTES, dir_size, free_bytes
from vidette.collect.prune import DEFAULT_MIN_AGE_S
from vidette.collect.ring import RING_DIR
from vidette.core.config import VidetteConfig
from vidette.units import format_size, parse_size


@dataclass(frozen=True)
class Pressure:
    dataset: Dataset
    reasons: tuple[str, ...]  # for the log: why this folder calls a run
    size_bytes: int
    cap_bytes: int | None  # the collector's --max-size (None: not known)
    low_bytes: int | None  # over its high water: make room down to this (None: no need)
    device: int  # the disk it is on: folders on one disk share its need
    free_bytes: int
    disk_target_bytes: int | None  # its disk is low: free it up to this (None: no need)
    min_age_s: float  # nothing younger is deleted: the collector's --prune-min-age

    def line(self) -> str:
        return f"{self.dataset.camera}: {', '.join(self.reasons)}"


def _device(path: Path) -> int:
    try:
        return os.stat(path).st_dev
    except OSError:
        return -1


def _clock(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%H:%M")


def pressures(
    config: VidetteConfig,
    now: float,
    *,
    since: float,
    measure: Callable[[Path], int] | None = None,
    free: Callable[[Path], int] = free_bytes,
) -> list[Pressure]:
    """The folders that call an early run now (empty: none). `since`: when the last run
    started (lost clips before it are its business). Blocking: walks each folder (about a
    tenth of a second for 30 GB of clips)."""
    early = config.archive.early
    margin = parse_size(early.disk_margin)
    size_of = measure or (lambda path: dir_size(path, skip=(RING_DIR,)))
    found: list[Pressure] = []
    for ds in datasets(config):
        path = ds.path.expanduser()
        if not path.is_dir():
            continue
        limits = collect_limits(path)
        try:
            size, room = size_of(path), free(path)
        except OSError:
            continue
        reasons: list[str] = []
        low: int | None = None
        cap = limits.max_size_bytes
        if cap is not None and size >= cap * early.high_water:
            reasons.append(f"{size / cap:.0%} of its {format_size(cap)} cap")
            low = int(cap * early.low_water)
        floor = limits.min_free_bytes or DEFAULT_MIN_FREE_BYTES
        disk_target: int | None = None
        if room < floor + margin:
            reasons.append(
                f"{format_size(room)} free on its disk, the floor is {format_size(floor)}"
            )
            disk_target = floor + 2 * margin
        lost = [at for at in limits.not_kept_at if at > since]
        if lost:
            reasons.append(f"{len(lost)} clip(s) not kept since {_clock(min(lost))}")
        if not reasons:
            continue
        found.append(
            Pressure(
                dataset=ds,
                reasons=tuple(reasons),
                size_bytes=size,
                cap_bytes=cap,
                low_bytes=low,
                device=_device(path),
                free_bytes=room,
                disk_target_bytes=disk_target,
                min_age_s=(
                    limits.prune_min_age_s
                    if limits.prune_min_age_s is not None
                    else DEFAULT_MIN_AGE_S
                ),
            )
        )
    return found
