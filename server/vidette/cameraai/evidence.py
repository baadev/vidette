"""The camera's own detector over a stretch of time, and the one rule that uses it.

A watcher asks the camera every second or so which of its classes are "on" right now
(`Sample`). For an event, `summarize` looks at the samples from a little before the clip
started to a little after it ended, and says which classes the camera saw at all, for how
long, and whether the samples cover the stretch well enough to be trusted
(`covered`): a camera that did not answer for half the clip says nothing.

`camera_rule` is deliberately narrow (ADR-0024):

- the camera saw a **person**: the clip is judged first (`now`), even when Vidette's own
  detector found nobody: a second detector agreeing is not needed for a look;
- the camera saw **only an animal** (no person at any moment, the samples cover the clip)
  and Vidette's own detector's best person score stays below `animal_max_person`: the
  clip is not judged (`skip`), so no person alert can come from it. Both detectors must
  miss a person for it to be lost, and the camera must have seen the animal;
- anything else: nothing changes.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

CLASSES = ("people", "vehicle", "dog_cat")
MIN_COVER = 0.6  # this share of the expected samples must have arrived


@dataclass(frozen=True)
class Sample:
    """What the camera said at one moment: the classes that were on."""

    at: float  # epoch seconds, this machine's clock
    on: frozenset[str]


class SampleRing:
    """The last `keep_s` seconds of samples of one camera."""

    def __init__(self, keep_s: float) -> None:
        self._keep_s = keep_s
        self._samples: deque[Sample] = deque()

    def add(self, sample: Sample) -> None:
        self._samples.append(sample)
        while self._samples and self._samples[0].at < sample.at - self._keep_s:
            self._samples.popleft()

    def between(self, start: float, end: float) -> list[Sample]:
        return [s for s in self._samples if start <= s.at <= end]

    def __len__(self) -> int:
        return len(self._samples)


def summarize(
    samples: Iterable[Sample],
    start: float,
    end: float,
    *,
    every_s: float,
    source: str,
) -> dict[str, Any]:
    """`intent.camera_ai` for the stretch start..end (already padded by the caller)."""
    found = sorted(samples, key=lambda s: s.at)
    seconds: dict[str, float] = dict.fromkeys(CLASSES, 0.0)
    for index, sample in enumerate(found):
        if index + 1 < len(found):
            step = min(found[index + 1].at - sample.at, 3 * every_s)
        else:
            step = every_s
        for name in sample.on:
            if name in seconds:
                seconds[name] += step
    expected = max(1.0, (end - start) / every_s)
    cover = min(1.0, len(found) / expected)
    seen = {name: any(name in s.on for s in found) for name in CLASSES}
    return {
        **seen,
        "seconds": {k: round(v, 1) for k, v in seconds.items() if v},
        "polls": len(found),
        "cover": round(cover, 2),
        "covered": cover >= MIN_COVER,
        "source": source,
    }


def on_classes(state: Mapping[str, Any], supported: Iterable[str] = CLASSES) -> frozenset[str]:
    """The classes that are on in a camera's answer `{"people": {"alarm_state": 1}, …}`
    (Reolink's GetAiState shape; another vendor converts to it)."""
    on = set()
    for name in supported:
        value = state.get(name)
        if isinstance(value, Mapping) and value.get("alarm_state") == 1:
            on.add(name)
    return frozenset(on)


@dataclass(frozen=True)
class CameraRule:
    """What the camera's detector changes for one clip: the pre-filter class it must
    have, the reason code and the words for the event."""

    klass: str  # "now" | "skip"
    reason: str
    why: str


def camera_rule(
    record: Mapping[str, Any] | None, person_score: float, *, animal_max_person: float
) -> CameraRule | None:
    """See the module docs. `person_score` is Vidette's own detector's best person score
    on the clip (0 when it saw nobody)."""
    if not record or not record.get("covered"):
        return None
    if record.get("people"):
        return CameraRule("now", "camera_person", "the camera's own detector saw a person")
    if record.get("dog_cat") and person_score < animal_max_person:
        return CameraRule(
            "skip", "camera_animal", "the camera's own detector saw an animal and nobody"
        )
    return None
