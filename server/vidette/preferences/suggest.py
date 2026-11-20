"""A clear pattern in the household's ratings becomes a proposed policy rule (ADR-0033).

A key is one scenario of one policy on one camera, by day or at night (the `night`
window of `understanding.preferences`). When a key has, within `suggest_window`, not one
alert rated useful and at least `suggest_after` rated not useful *because they were not
needed* (right but not needed, passers-by; from older answers, their own car, a car
driving past) that a rule could act on (not protected: `vidette.preferences.guard`),
Vidette proposes a `digest_only` rule for it: that scenario on that camera at those hours
goes to the evening digest. Other reasons neither count nor stop it: a wrong description,
an animal or "ours" say the judge or the face check was wrong, and a rule on the scenario
would then hide the real thing too. It proposes; it never writes the config on its own.
The proposal, the household's answer and the change it made are kept in the database
(meta `preferences.suggestion:<key>`), so a key that was declined is not proposed again
until twice as many ratings say the same, and an applied one never.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from vidette.core.config import DigestRuleConfig, PolicyConfig, VidetteConfig
from vidette.db import EventRow
from vidette.preferences.guard import is_night, protected, rule_covering
from vidette.preferences.ratings import NOT_NEEDED_EXAMPLE, read
from vidette.telegram.routing import alerting_verdict

META_PREFIX = "preferences.suggestion:"
Daypart = Literal["day", "night"]
Status = Literal["proposed", "applied", "declined", "failed"]


@dataclass(frozen=True)
class Suggestion:
    policy: str
    scenario: str
    camera: str
    daypart: Daypart
    hours: str  # "07:00-21:00": the daypart as a local-time window
    rated: int  # rated alerts of this key in the window, none useful
    actionable: int  # of those, not needed and not protected: what a rule would act on
    reasons: dict[str, int] = field(default_factory=dict)  # why they were not useful
    events: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.policy}:{self.scenario}:{self.camera}:{self.daypart}"

    def rule(self) -> DigestRuleConfig:
        """The rule Apply writes: a few words of evidence in `note`."""
        return DigestRuleConfig(
            scenario=self.scenario,
            cameras=[self.camera],
            hours=self.hours,
            note=f"{self.rated} rated, none useful, by {self.daypart} (ADR-0033)",
        )


@dataclass
class Record:
    """What is kept for a key: the suggestion and what became of it."""

    status: Status
    suggestion: dict[str, Any]
    at: float
    message: dict[str, int] | None = None  # {chat, message_id} of the proposal
    answered_at: float | None = None
    by: str | None = None  # "telegram" | "cli"
    backup: str | None = None  # the copy of the config made before Apply wrote it
    error: str | None = None

    def dumps(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def loads(cls, text: str | None) -> Record | None:
        if not text:
            return None
        try:
            data = json.loads(text)
            return cls(**{k: data.get(k) for k in cls.__dataclass_fields__ if k in data})
        except (ValueError, TypeError):
            return None

    def as_suggestion(self) -> Suggestion:
        data = dict(self.suggestion)
        data["reasons"] = dict(data.get("reasons") or {})
        data["events"] = tuple(data.get("events") or ())
        return Suggestion(**data)


def day_hours(night: str) -> str:
    """The complement of the night window: "21:00-07:00" → "07:00-21:00"."""
    start, end = night.split("-")
    return f"{end}-{start}"


def _policy(config: VidetteConfig, name: str | None) -> PolicyConfig | None:
    return next((p for p in config.policies if p.name == name), None)


def find(config: VidetteConfig, rows: Iterable[EventRow], *, now: float) -> list[Suggestion]:
    """Every key the ratings in `rows` argue for (see the module docs), the strongest
    first. Keys a `digest_only` rule already covers are left out."""
    settings = config.understanding.preferences
    since = now - settings.suggest_window_s
    also = config.calibration.protect
    groups: dict[tuple[str, str, str, Daypart], list[tuple[EventRow, Mapping[str, Any], bool]]]
    groups = {}
    for row in rows:
        if row.started_at < since or row.state != "confirmed":
            continue
        review = (row.intent or {}).get("review")
        rating = read(review if isinstance(review, Mapping) else None, row.feedback)
        if rating is None or rating.test or rating.useful is None:
            continue
        verdict = alerting_verdict(row.intent, row.policy)
        policy = _policy(config, row.policy or verdict.get("policy"))
        scenario = verdict.get("label")
        if policy is None or not isinstance(scenario, str):
            continue
        daypart: Daypart = "night" if is_night(settings, row.started_at) else "day"
        key = (policy.name, scenario, row.camera, daypart)
        people = (row.intent or {}).get("people")
        guarded = protected(
            policy, verdict, people if isinstance(people, Mapping) else None, row.started_at,
            settings=settings, also_protect=also,
        )  # fmt: skip
        said = {"useful": rating.useful, "reason": rating.reason}
        groups.setdefault(key, []).append((row, said, guarded is None))
    found: list[Suggestion] = []
    night = settings.night
    for (policy_name, scenario, camera, daypart), items in groups.items():
        if any(said["useful"] for _row, said, _free in items):
            continue
        actionable = [
            row for row, said, free in items if free and said["reason"] in NOT_NEEDED_EXAMPLE
        ]
        if len(actionable) < settings.suggest_after:
            continue
        policy = _policy(config, policy_name)
        assert policy is not None
        hours = night if daypart == "night" else day_hours(night)
        if rule_covering(policy, scenario, camera, actionable[-1].started_at) is not None:
            continue  # a rule already covers it (by hand, or applied before)
        reasons = Counter(str(said["reason"] or "none") for _row, said, _free in items)
        found.append(
            Suggestion(
                policy=policy_name, scenario=scenario, camera=camera, daypart=daypart,
                hours=hours, rated=len(items), actionable=len(actionable),
                reasons=dict(reasons.most_common()),
                events=tuple(row.id for row in actionable[-20:]),
            )
        )  # fmt: skip
    return sorted(found, key=lambda s: (-s.rated, s.key))


def worth_asking(suggestion: Suggestion, record: Record | None) -> bool:
    """Whether to propose it: never asked, or declined and the evidence has doubled."""
    if record is None:
        return True
    if record.status == "declined":
        before = int(record.suggestion.get("rated") or 0)
        return suggestion.rated >= 2 * max(before, 1)
    return record.status == "failed"
