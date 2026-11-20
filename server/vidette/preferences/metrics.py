"""Useful rate of the alerts the household rated: in all, by camera, by scenario and by
time of day, for /status and `vidette eval alerts` (ADR-0033).

"Useful" is the household's own word for an alert: 👍 useful, or 👎 not useful (for any
reason, a wrong description included). Answers given before ADR-0033 count as useful
when they said "right" and not useful when they said "false alarm"; how many of the
ratings were read that way is said next to the numbers (`inferred`). Staged tests
(ADR-0022) are left out.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from vidette.db import EventRow
from vidette.preferences.ratings import read
from vidette.telegram.routing import alerting_verdict

# (name, first hour, end hour): the parts of a day the numbers are split by
PARTS_OF_DAY: tuple[tuple[str, int, int], ...] = (
    ("night", 0, 6),
    ("morning", 6, 12),
    ("afternoon", 12, 18),
    ("evening", 18, 24),
)


def part_of_day(at: float) -> str:
    hour = datetime.fromtimestamp(at).hour
    return next(name for name, start, end in PARTS_OF_DAY if start <= hour < end)


@dataclass(frozen=True)
class Rated:
    """One rated alert, as the numbers need it."""

    camera: str
    scenario: str | None
    at: float
    useful: bool
    said: bool = True  # False: read from an answer given before ADR-0033
    reason: str | None = None


@dataclass
class Tally:
    useful: int = 0
    rated: int = 0

    def add(self, useful: bool) -> None:
        self.rated += 1
        self.useful += int(useful)

    @property
    def rate(self) -> float | None:
        return self.useful / self.rated if self.rated else None

    def text(self) -> str:
        return f"{self.useful}/{self.rated}"


@dataclass
class Usefulness:
    since: float
    total: Tally = field(default_factory=Tally)
    by_camera: dict[str, Tally] = field(default_factory=dict)
    by_scenario: dict[str, Tally] = field(default_factory=dict)
    by_time: dict[str, Tally] = field(default_factory=dict)
    inferred: int = 0  # of the ratings, read from answers given before ADR-0033
    reasons: Counter[str] = field(default_factory=Counter)  # why not useful

    def as_json(self) -> dict[str, object]:
        def tallies(found: Mapping[str, Tally]) -> dict[str, dict[str, int]]:
            return {k: {"useful": v.useful, "rated": v.rated} for k, v in found.items()}

        return {
            "since": self.since,
            "useful": self.total.useful,
            "rated": self.total.rated,
            "inferred": self.inferred,
            "by_camera": tallies(self.by_camera),
            "by_scenario": tallies(self.by_scenario),
            "by_time": tallies(self.by_time),
            "reasons": dict(self.reasons.most_common()),
        }


def tally(items: Iterable[Rated], *, since: float = 0.0) -> Usefulness:
    found = Usefulness(since=since)
    for item in sorted(items, key=lambda i: i.at):
        if item.at < since:
            continue
        found.total.add(item.useful)
        found.by_camera.setdefault(item.camera, Tally()).add(item.useful)
        found.by_scenario.setdefault(item.scenario or "-", Tally()).add(item.useful)
        found.by_time.setdefault(part_of_day(item.at), Tally()).add(item.useful)
        found.inferred += int(not item.said)
        if not item.useful:
            found.reasons[item.reason or "none"] += 1
    order = [name for name, _start, _end in PARTS_OF_DAY]
    found.by_time = {k: found.by_time[k] for k in order if k in found.by_time}
    return found


def rated_events(rows: Iterable[EventRow]) -> list[Rated]:
    """The rated alerts among events (their feedback and `intent.review`)."""
    found = []
    for row in rows:
        if row.feedback is None or row.state != "confirmed":
            continue
        review = (row.intent or {}).get("review")
        rating = read(review if isinstance(review, Mapping) else None, row.feedback)
        if rating is None or rating.test or rating.useful is None:
            continue
        label = alerting_verdict(row.intent, row.policy).get("label")
        found.append(
            Rated(
                camera=row.camera,
                scenario=label if isinstance(label, str) else None,
                at=row.started_at,
                useful=rating.useful,
                said=rating.said,
                reason=rating.reason,
            )
        )
    return found
