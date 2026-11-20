"""What a learned preference may do to an alert, and what it may never touch (ADR-0033).

The one thing it may do: send an alert to the evening digest instead of waking anyone.
The event stays confirmed, keeps its verdict and its labels, and the digest lists it
with why. It never drops an event, never raises a level and never changes a scenario.

Two sources may ask for it:

- `rule`: the policy's `digest_only` (written by hand, or by Vidette when the household
  tapped Apply under a suggestion) covers the scenario on this camera at this hour;
- `preference`: with `understanding.preferences.enabled` and `lower`, the judge that
  decided said `owner_wants: no` (the event looks like the household's "not needed"
  examples and unlike its "useful" ones).

Neither acts on a protected alert, checked again for every alert, whatever was written:

- `critical`: the scenario's level, or the level the verdict was raised to, wakes
  `always` (a door or gate tried, a car tampered with, ...);
- `protected`: the scenario or its level is named in `understanding.preferences.protect`
  or `calibration.protect`;
- `raised`: the recurrence rule (ADR-0014) or the household-vehicles rule for a stranger
  (ADR-0032) raised it;
- `stranger_at_night`: in the `night` window, someone the face check did not recognise
  (a judge that counted people and not everyone recognised, or did not say how many).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any, Literal

from vidette.core.config import PolicyConfig, PreferencesConfig, Wake, in_window
from vidette.people.recurrence import was_raised
from vidette.telegram.routing import known_only

Protection = Literal["critical", "protected", "raised", "stranger_at_night"]


def minute_of_day(at: float) -> int:
    moment = datetime.fromtimestamp(at)
    return moment.hour * 60 + moment.minute


def is_night(settings: PreferencesConfig, at: float) -> bool:
    return in_window(settings.night_minutes, minute_of_day(at))


def critical(policy: PolicyConfig, scenario: str | None, level: str | None = None) -> bool:
    """The scenario's own level, or the level the verdict carries, wakes always."""
    found = policy.scenario_level(scenario)
    if found is not None and found[1].wake is Wake.always:
        return True
    raised_to = policy.levels.get(level) if isinstance(level, str) else None
    return raised_to is not None and raised_to.wake is Wake.always


def protected(
    policy: PolicyConfig,
    verdict: Mapping[str, Any],
    people: Mapping[str, Any] | None,
    at: float,
    *,
    settings: PreferencesConfig,
    also_protect: Collection[str] = (),
) -> Protection | None:
    """Why no preference may touch this alert, or None (see the module docs).
    `verdict` is a verdict record (`intent.verdicts[]`); `also_protect` the scenarios
    and levels of `calibration.protect`."""
    scenario = verdict.get("label") if isinstance(verdict.get("label"), str) else None
    level = verdict.get("level") if isinstance(verdict.get("level"), str) else None
    if critical(policy, scenario, level):
        return "critical"
    found = policy.scenario_level(scenario)
    names = {scenario, level, None if found is None else found[0]} - {None}
    if names & (set(settings.protect) | set(also_protect)):
        return "protected"
    if was_raised(policy, verdict) or verdict.get("vehicle_rule") == "stranger":
        return "raised"
    persons = verdict.get("persons")
    counted = persons if isinstance(persons, int) and not isinstance(persons, bool) else None
    someone = counted is None or counted > 0
    if someone and is_night(settings, at) and not known_only(people, counted):
        return "stranger_at_night"
    return None


def rule_covering(policy: PolicyConfig, scenario: str | None, camera: str, at: float) -> int | None:
    """The index of the policy's first `digest_only` rule that covers this, or None."""
    minute = minute_of_day(at)
    for index, rule in enumerate(policy.digest_only):
        if rule.covers(scenario, camera, minute):
            return index
    return None


def lowering(
    policy: PolicyConfig,
    verdict: Mapping[str, Any],
    people: Mapping[str, Any] | None,
    camera: str,
    at: float,
    *,
    settings: PreferencesConfig,
    also_protect: Collection[str] = (),
) -> dict[str, Any] | None:
    """What is kept on the event as `intent.lowered` for an alert a rule or a preference
    asked to send to the digest: `{"by": "rule" | "preference", ...}`, with `kept` (the
    protection) when it still wakes as the policy says. None when nothing asked."""
    if verdict.get("alert") is not True:
        return None
    scenario = verdict.get("label") if isinstance(verdict.get("label"), str) else None
    asked: dict[str, Any] | None = None
    index = rule_covering(policy, scenario, camera, at)
    if index is not None:
        rule = policy.digest_only[index]
        asked = {"by": "rule", "rule": index, "scenario": rule.scenario}
        if rule.hours:
            asked["hours"] = rule.hours
    elif settings.enabled and settings.lower and verdict.get("owner_wants") == "no":
        asked = {"by": "preference"}
    if asked is None:
        return None
    why = protected(policy, verdict, people, at, settings=settings, also_protect=also_protect)
    if why is not None:
        asked["kept"] = why
    return asked


def digest_bound(intent: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """`intent.lowered` when it sends the alert to the digest (not `kept`), else None."""
    found = (intent or {}).get("lowered")
    if isinstance(found, Mapping) and found.get("by") and not found.get("kept"):
        return found
    return None
