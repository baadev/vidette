"""Only the household in view: `known_people: quiet` sends the alert to the digest (ADR-0037).

A policy's `known_people: quiet` says that the household's own comings and goings need no
alert. Told to the judge of a policy without levels, it is a hint the model weighs
against what it sees. Here it is a rule, applied after the judge to an alert of the
policy at any level, `wake: always` included: when the local face check is sure that
everyone present is someone enrolled, the alert goes to the evening digest instead of
waking anyone. The event stays confirmed and keeps its verdict and level; the record is
kept as `intent.lowered`, where a learned preference keeps its own (ADR-0033):

    {"by": "household", "scenario": "door_or_gate_attempt", "level": "critical",
     "wake": "always", "people": 2, "score": 0.53}

"Sure that everyone present is the household" is narrow on purpose, so that a doubt
wakes someone (ADR-0012's fail-toward-alerting rule). All of:

- `others`: everyone the face check saw is enrolled: no readable face that matches
  nobody, no face too small to tell that is not on a recognised person's track
  (ADR-0034), no familiar neighbour or other numbered identity (they are not the
  household);
- `count`: the judge counted people, at least one, and no more than were recognised.
  A verdict about something no person in view did (a car bumped by a passing one) is
  not explained by the household standing next to it;
- `tracks`: the person detector followed the people through the clip and every track
  it made carries a face recognised as one of them. A person whose face never turned to
  the camera is a track without one; without tracks nobody can say who else was there;
- `borderline`: every recognition is at least `MARGIN` above that person's threshold
  (the global one, or their own when "not them" answers raised it).

Never:

- in test mode (vidette.testmode): the household counts as strangers then, and the rule
  has nobody recognised to go on;
- `raised`: when the recurrence rule (ADR-0014) or the household-vehicles rule for a
  stranger (ADR-0032) raised the verdict;
- `protected`: for a scenario or level named in `understanding.preferences.protect` or
  `calibration.protect`, the lists of what never leaves the alerts.

When the rule asks (the policy is quiet, the verdict an alert, someone enrolled was
recognised) but one of these keeps it waking, the record says why (`kept`), as a
learned preference's does (vidette.preferences.guard).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Literal

from pydantic import ValidationError

from vidette import testmode
from vidette.core.config import PolicyConfig
from vidette.people.check import MAX_SEEN
from vidette.people.recurrence import was_raised
from vidette.people.report import PeopleReport, SeenPerson

# How far above the match threshold a recognition must be to quiet an alert. From the
# scores of one deployment (ADR-0037): faces that matched nobody run right up to the
# 0.40 threshold (22 of 413 between 0.38 and 0.40), so a match just above it comes from
# where the two overlap, and 37 % of that deployment's recognitions were within 0.02 of
# it; between different anonymous identities, 1.1 % of clear-face pairs reached 0.45 and
# 0.27 % reached 0.50. A gallery match is the best of many comparisons (up to 60
# references against every face of the clip), so its tail is fatter than a pair's. At
# 0.50 (0.40 + 0.10) Vidette already takes two faces for one person
# (`people.identities.match`).
MARGIN = 0.10

Kept = Literal["protected", "raised", "others", "count", "tracks", "borderline"]


def floor(person: SeenPerson, report: PeopleReport) -> float:
    """The score this recognition must reach to quiet an alert."""
    return round(max(report.threshold, person.threshold or 0.0) + MARGIN, 3)


def _report(people: Mapping[str, Any] | None) -> PeopleReport | None:
    if not isinstance(people, Mapping) or "seen" not in people or people.get("error"):
        return None
    try:
        return PeopleReport.model_validate(people)
    except ValidationError:
        return None


def _untracked(report: PeopleReport) -> bool:
    """A person track no recognised face is on, or no tracks to tell."""
    if not report.tracks:
        return True
    named = {track for person in report.known for track in person.tracks}
    return any(track not in named for track in range(1, report.tracks + 1))


def _kept(
    policy: PolicyConfig,
    verdict: Mapping[str, Any],
    report: PeopleReport,
    protect: Collection[str],
) -> Kept | None:
    scenario = verdict.get("label") if isinstance(verdict.get("label"), str) else None
    level = verdict.get("level") if isinstance(verdict.get("level"), str) else None
    found = policy.scenario_level(scenario)
    names = {scenario, level, None if found is None else found[0]} - {None}
    if names & set(protect):
        return "protected"
    if was_raised(policy, verdict) or verdict.get("vehicle_rule") == "stranger":
        return "raised"
    known = report.known
    if len(known) < len(report.seen) or len(report.seen) >= MAX_SEEN:
        return "others"  # someone not enrolled, or more people than a report lists
    persons = verdict.get("persons")
    if isinstance(persons, bool) or not isinstance(persons, int):
        return "count"
    if not 1 <= persons <= len(known):
        return "count"
    if _untracked(report):
        return "tracks"
    if any(person.score < floor(person, report) for person in known):
        return "borderline"
    return None


def household_quiet(
    policy: PolicyConfig,
    verdict: Mapping[str, Any],
    intent: Mapping[str, Any] | None,
    *,
    protect: Collection[str] = (),
) -> dict[str, Any] | None:
    """`intent.lowered` for an alert the household's quiet rule sends to the digest, with
    `kept` when it still wakes (see the module docs); None when the rule does not ask.
    `verdict` is a verdict record (`intent.verdicts[]`), `intent` the event's (its
    `people` and `test_mode`), `protect` the scenarios and levels of
    `understanding.preferences.protect` and `calibration.protect`."""
    if policy.known_people != "quiet" or verdict.get("alert") is not True:
        return None
    if testmode.is_test(intent):
        return None
    report = _report(testmode.alerting_people(intent))
    if report is None or not report.known:
        return None
    scenario = verdict.get("label") if isinstance(verdict.get("label"), str) else None
    record: dict[str, Any] = {"by": "household"}
    if scenario is not None:
        record["scenario"] = scenario
    if isinstance(verdict.get("level"), str):
        record["level"] = verdict["level"]
    record["wake"] = policy.wake_for(scenario).value
    record["people"] = len(report.known)
    record["score"] = min(person.score for person in report.known)
    why = _kept(policy, verdict, report, protect)
    if why is not None:
        record["kept"] = why
    return record


__all__ = ["MARGIN", "Kept", "floor", "household_quiet"]
