"""The judge interface: an incident, a policy in plain language, a structured verdict.

A judge sees what a person would see (the incident facts from upstream and its media)
and the policy text a person wrote. It never sees the evaluation's ground truth: the
`alert_on` list of a dataset policy stays in `vidette.eval`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from vidette.core.config import PolicyConfig, Wake
from vidette.core.incidents import Incident
from vidette.people.report import PeopleReport
from vidette.streamhealth import StreamHealth


@dataclass(frozen=True)
class LevelText:
    """One level of a policy as the judge hears it: its scenarios and whether they alert."""

    name: str
    alerts: bool
    scenarios: tuple[tuple[str, str], ...]  # (scenario id, what it means)


@dataclass(frozen=True)
class PolicyText:
    """What the judge is told: the policy's name and its plain-language description.

    `known_people`: "quiet" adds the rule that people recognized as known never need an
    alert by themselves (docs/people.md), told to a judge without levels; at any level the
    rule is applied after the judge (vidette.people.quiet, ADR-0037). "judge" (default)
    only reports who was seen.
    `levels`: with levels the judge names one scenario (or "other") instead of answering
    alert / silent, and the scenario's level decides whether it is an alert."""

    name: str
    description: str
    known_people: str = "judge"
    levels: tuple[LevelText, ...] = ()
    # how sure a judge must be before its alert counts (the policy's sensitivity); never
    # told to a model: two judges' opinions are weighed with it (vidette.verdicts.routed)
    min_confidence: float = 0.0
    # the policy's household_vehicles rule (ADR-0032): (stranger, household) scenarios;
    # never told to a model, applied to its answer (vidette.verdicts.vehicles)
    vehicle_rule: tuple[str, str | None] | None = None
    # its `trust` scenarios and `trust_hours` (ADR-0038): the judge's own "walked past"
    # stands in those hours (minutes of the local day; None: at any hour)
    vehicle_trust: tuple[str, ...] = ()
    vehicle_trust_hours: tuple[int, int] | None = None

    def scenario_level(self, scenario: str | None) -> LevelText | None:
        return next(
            (level for level in self.levels if any(s == scenario for s, _ in level.scenarios)),
            None,
        )


def policy_text(policy: PolicyConfig, *, test_mode: bool = False) -> PolicyText:
    """A config policy as the judge hears it (live and in tools alike). In test mode
    (`vidette.testmode`) without the `known_people: quiet` rule: the household counts as
    strangers."""
    levels = tuple(
        LevelText(
            name=name,
            alerts=level.wake is not Wake.never,
            scenarios=tuple(
                (sid, scenario.description) for sid, scenario in level.scenario_configs().items()
            ),
        )
        for name, level in policy.levels.items()
    )
    rule = policy.household_vehicles
    return PolicyText(
        policy.name,
        policy.description,
        "judge" if test_mode else policy.known_people,
        levels,
        min_confidence=policy.sensitivity.min_confidence,
        vehicle_rule=None if rule is None else (rule.stranger, rule.household),
        vehicle_trust=() if rule is None else tuple(rule.trust),
        vehicle_trust_hours=None if rule is None else rule.trust_window,
    )


@dataclass(frozen=True)
class FrameSet:
    """The frames chosen for one case (vidette.verdicts.frames): files on disk, their
    times in the clip (None when unknown), how they were chosen, and the clip's stream
    health when there was a clip."""

    paths: list[Path]
    times: list[float | None] = field(default_factory=list)
    method: str = "images"  # "activity", "spread" (a video, nothing moved), "images",
    # or "person" (a window around a person, vidette.verdicts.windows)
    duration_s: float | None = None
    health: StreamHealth | None = None
    note: str | None = None  # told to the judge after the frame times (a window's place)

    def timed(self) -> list[tuple[Path, float | None]]:
        times = self.times if len(self.times) == len(self.paths) else [None] * len(self.paths)
        return list(zip(self.paths, times, strict=True))


@dataclass(frozen=True)
class PreferenceText:
    """Examples of what the household wants to be woken for on one camera (ADR-0033):
    the judge's own one-line descriptions of alerts it rated, newest first, each with
    "day" or "night". Never images, never names or plates (vidette.preferences.memory)."""

    useful: tuple[str, ...] = ()
    not_needed: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.useful or self.not_needed)


OwnerWants = Literal["yes", "no", "unsure"]


@dataclass(frozen=True)
class Case:
    """One incident to judge, with whatever media is at hand (frames or clips on disk),
    and the local face check's report when known people are enabled. `frames`: frames
    already chosen for it (the verdict worker chooses once for every policy)."""

    incident: Incident
    media: tuple[Path, ...] = field(default=())
    people: PeopleReport | None = None
    frames: FrameSet | None = None
    context: str | None = None  # one line about an alert minutes before (incident mode)
    # the pre-filter's decision on the clip (`intent.triage`: class, reason, why): which
    # judge it goes to (vidette.verdicts.routed); never told to a model
    triage: Mapping[str, Any] | None = None
    # the second opinion of two judges (ADR-0027): only the judge that has not judged
    # this clip yet is asked (vidette.verdicts.routed)
    second_opinion: bool = False
    # what the household rated useful or not needed on this camera (ADR-0033): told to
    # every judge apart from the policy, which answers `owner_wants`
    preferences: PreferenceText | None = None
    # test mode (vidette.testmode): the household counts as strangers. `people` already
    # reads them so; a judge shows no reference photo of them either (ADR-0029)
    household_unknown: bool = False


JudgeKind = Literal["cloud", "local"]


class Opinion(BaseModel):
    """What one of two judges said about a clip (ADR-0027), kept next to the verdict that
    counts so the household and `vidette eval alerts` can compare them. `alert`: the
    judge's alert counts at the policy's sensitivity. `pending`: it has not answered yet
    (the local model judges in its own time); `error`: it gave no answer (a VlmError kind,
    or "too_late" when its turn never came)."""

    judge: JudgeKind
    alert: bool = False
    abstained: bool = False
    pending: bool = False
    error: str | None = None
    label: str | None = None
    level: str | None = None
    confidence: float | None = None
    persons: int | None = None
    rationale: str | None = None
    model: str | None = None
    owner_wants: OwnerWants | None = None  # with the household's examples (ADR-0033)

    @property
    def answered(self) -> bool:
        """It said alert or not: not waiting, not failed, not unsure."""
        return not self.pending and self.error is None and not self.abstained


class Verdict(BaseModel):
    alert: bool
    abstained: bool = False  # the judge had nothing to go on; counted as "no alert"
    label: str | None = None  # e.g. "entry_attempt", "delivery", "passer_by"
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rationale: str | None = None
    vlm_calls: int = Field(default=0, ge=0)  # model calls actually made for this verdict
    images_sent: int = Field(default=0, ge=0)
    # Measured on the call (VLM judges only): wall time, tokens, and the cost estimated
    # from configured prices. `cost_usd` None means unknown (no prices), not free.
    latency_s: float | None = Field(default=None, ge=0)
    tokens_in: int | None = Field(default=None, ge=0)
    tokens_out: int | None = Field(default=None, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    model: str | None = None
    # Policies with levels: the level of the scenario named in `label` (None for "other")
    # and how many different people the judge saw (None when it did not say).
    level: str | None = None
    persons: int | None = Field(default=None, ge=0)
    # When a person is first in view, seconds into the clip (the judge names the frame).
    person_at_s: float | None = Field(default=None, ge=0)
    # the times of the frames that show what the verdict is about, clearest first: the
    # alert's album shows these, not frames of an empty street (ADR-0017)
    subject_at_s: list[float] = Field(default_factory=list)
    # Set when the model gave no answer because the call failed (a VlmError kind:
    # timeout, network, auth, budget, …): the router then asks another judge.
    error: str | None = None
    # Which judge answered and why, when the clip was routed (vidette.verdicts.routed):
    # "cloud", "local", "local: cloud timeout", "cloud: checked a local alert", …
    route: str | None = None
    # With two judges (ADR-0027): what each said, the cloud's first; empty with one judge
    opinions: list[Opinion] = Field(default_factory=list)
    # The household's own vehicles (ADR-0032): the id of the one the judge said a person
    # touched, opened, leaned into, looked inside, sat on or hit; how the policy's
    # household_vehicles rule read the person ("stranger": not recognised as enrolled,
    # "household": everyone recognised; ADR-0038: "nobody", the judge counted no one, and
    # "trusted", its own "walked past" stood in the rule's trust hours: nothing raised);
    # and the scenario the judge itself named when the rule replaced it (`label` is then
    # the rule's)
    household_vehicle: str | None = None
    vehicle_rule: Literal["stranger", "household", "nobody", "trusted"] | None = None
    named: str | None = None
    # With the household's examples (ADR-0033): whether this event looks like one it
    # wants to be woken for. Only ever lowers an alert to the digest, and never a
    # protected one (vidette.preferences.guard); None when no examples were given.
    owner_wants: OwnerWants | None = None
    # A stronger model's second look at the alert (ADR-0042): its model, scenario, level,
    # confidence, words, whether it alerted, and `vetoed` (the scenario it stopped)
    second_look: dict[str, Any] | None = None

    def opinion(self, judge: JudgeKind) -> Opinion | None:
        return next((o for o in self.opinions if o.judge == judge), None)


class Judge(Protocol):
    """Anything that turns (case, policy) into a verdict.

    `name` is the stable id used on the command line and in reports. `judge` must not
    raise for ordinary bad input: return an abstaining verdict with a rationale instead.
    """

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str: ...

    async def judge(self, case: Case, policy: PolicyText) -> Verdict: ...
