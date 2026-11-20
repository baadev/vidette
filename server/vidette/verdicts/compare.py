"""Two judges side by side (ADR-0027): how often they agreed, who said alert alone, and
who the household's answers proved right.

The numbers come from what the service kept on each event (`intent.verdicts[].opinions`,
vidette.verdicts.routed), so they cost no model call: the bot's /status shows the last day
and week, and `vidette eval alerts --opinions` scores each way of deciding on the alerts
the household rated. Only verdicts with both opinions count; an opinion that never came
(the local model too late, a failed call, "can't tell") leaves its clip "without a pair".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError

from vidette import testmode
from vidette.core.config import PolicyConfig, VidetteConfig, Wake
from vidette.db import EventRow
from vidette.telegram.routing import alerting_verdict, decide
from vidette.verdicts.base import Opinion

Truth = Literal["right", "wrong", "disputed"]
Rule = Literal["either", "cloud", "local"]
RULES: tuple[Rule, ...] = ("either", "cloud", "local")


def opinions(intent: Mapping[str, Any] | None, policy: str | None) -> dict[str, Opinion]:
    """The opinions on the verdict that counts for the event, by judge."""
    verdict = alerting_verdict(intent, policy)
    found: dict[str, Opinion] = {}
    for raw in verdict.get("opinions") or []:
        if not isinstance(raw, Mapping):
            continue
        try:
            opinion = Opinion.model_validate(raw)
        except ValidationError:
            continue
        found.setdefault(opinion.judge, opinion)
    return found


def pair(row: EventRow) -> tuple[Opinion, Opinion] | None:
    """The cloud's and the local model's opinions on the event, when it has both."""
    found = opinions(row.intent, row.policy)
    cloud, local = found.get("cloud"), found.get("local")
    return None if cloud is None or local is None else (cloud, local)


def alone(config: VidetteConfig, row: EventRow, opinion: Opinion) -> bool | None:
    """Whether this judge alone would have woken someone (its alert, then the level's
    `wake` rule and the face check as the bot applies them, without quiet hours); None
    when it has no opinion."""
    if not opinion.answered:
        return None
    if not opinion.alert:
        return False
    verdict = alerting_verdict(row.intent, row.policy)
    name = row.policy or verdict.get("policy")
    policy: PolicyConfig | None = next((p for p in config.policies if p.name == name), None)
    wake = policy.wake_for(opinion.label) if policy is not None else Wake.unless_quiet
    people = (row.intent or {}).get("people")
    people = people if isinstance(people, Mapping) and "seen" in people else None
    return decide(wake, people, opinion.persons, quiet=False) == "alert"


def under(rule: Rule, cloud: bool | None, local: bool | None) -> bool | None:
    """What would have gone out if `rule` decided (None: neither had an opinion)."""
    if cloud is None and local is None:
        return None
    if rule == "either":
        return bool(cloud) or bool(local)
    first, other = (cloud, local) if rule == "cloud" else (local, cloud)
    return first if first is not None else other


@dataclass
class PairCounts:
    """Clips both judges were asked about, and how their answers fell."""

    clips: int = 0
    agree_alert: int = 0
    agree_quiet: int = 0
    only_cloud: int = 0
    only_local: int = 0
    unpaired: int = 0  # one of them gave no opinion

    @property
    def agree(self) -> int:
        return self.agree_alert + self.agree_quiet

    @property
    def compared(self) -> int:
        return self.clips - self.unpaired


def pair_counts(rows: Iterable[EventRow]) -> PairCounts:
    counts = PairCounts()
    for row in rows:
        found = pair(row)
        if found is None:
            continue
        cloud, local = found
        counts.clips += 1
        if not (cloud.answered and local.answered):
            counts.unpaired += 1
        elif cloud.alert and local.alert:
            counts.agree_alert += 1
        elif not cloud.alert and not local.alert:
            counts.agree_quiet += 1
        elif cloud.alert:
            counts.only_cloud += 1
        else:
            counts.only_local += 1
    return counts


def merge_truth(answers: Iterable[str]) -> Truth | None:
    said = set(answers)
    if not said:
        return None
    if said == {"right"}:
        return "right"
    if said == {"wrong"}:
        return "wrong"
    return "disputed"


@dataclass
class RatingSplit:
    """Rated alerts with both opinions: whose call the answer agreed with."""

    rated: int = 0
    cloud_right: int = 0
    local_right: int = 0


def rating_split(
    config: VidetteConfig, rows: Iterable[EventRow], answers: Mapping[str, Sequence[str]]
) -> RatingSplit:
    """A judge was right about an alert rated right when it alone would have sent it,
    and about one rated wrong when it alone would not have. Disputed answers, verdicts
    without both opinions and the events of test mode (vidette.testmode) are left out."""
    split = RatingSplit()
    for row in rows:
        if testmode.is_test(row.intent):
            continue
        truth = merge_truth(answers.get(row.id) or ())
        found = pair(row)
        if truth not in ("right", "wrong") or found is None:
            continue
        cloud, local = (alone(config, row, o) for o in found)
        if cloud is None or local is None:
            continue
        split.rated += 1
        split.cloud_right += int(cloud == (truth == "right"))
        split.local_right += int(local == (truth == "right"))
    return split


@dataclass
class RuleScore:
    """One way of deciding, scored on rated alerts (`vidette eval alerts`)."""

    rule: Rule
    right: int = 0
    right_fire: int = 0
    wrong: int = 0
    wrong_fire: int = 0

    @property
    def precision(self) -> float | None:
        fired = self.right_fire + self.wrong_fire
        return self.right_fire / fired if fired else None


def score_rules(items: Iterable[tuple[str, bool | None, bool | None]]) -> list[RuleScore]:
    """Each rule on (truth, would the cloud alone fire, would the local alone fire);
    truths other than right and wrong (disputed, not known) and items with no opinion
    at all are left out. `vidette eval alerts` scores usefulness the same way, with
    useful as "right" and not useful as "wrong"."""
    scores = {rule: RuleScore(rule) for rule in RULES}
    for truth, cloud, local in items:
        if truth not in ("right", "wrong"):
            continue
        for rule, score in scores.items():
            fires = under(rule, cloud, local)
            if fires is None:
                continue
            if truth == "right":
                score.right += 1
                score.right_fire += int(fires)
            else:
                score.wrong += 1
                score.wrong_fire += int(fires)
    return list(scores.values())
