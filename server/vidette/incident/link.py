"""The other cameras' events an alert is part of (ADR-0022, ADR-0023).

An alert is one clip of one camera. The person in it was often on another camera a
minute before; on a test deployment that other clip had been judged ordinary, and the
alert did not say it was the same person. When an alert goes out, the events of
the other cameras within `incident.link_within` of its moment that had a person are
looked at, and each gets the strongest evidence there is:

    face   the same enrolled person or anonymous identity in both (ADR-0012, ADR-0014)
    look   no face to compare, the cameras are neighbours, the clothes' colours are alike
           (vidette.incident.look) and the judge's model, shown both people, says it is
           the same one (vidette.incident.confirm): "probably the same person"
    time   only that: someone was there around then

Only `face` and `look` count as the same person. `look` is held back to `time` (the
reason kept in `check`) unless all of these hold (ADR-0023):

- both events surely had a person: the pre-filter's detector scored one at least
  `look_min_person`, or the judge (not abstaining) counted one and a detector box reached
  that score. The clothes come only from such boxes, `look_min_box_px` tall or more. An
  alert whose own person is unsure links nothing by clothes;
- the judge did not say the other event's person walked past (`passer_by`: "walks past
  and never approaches"); a person it let pass for another reason (at a parked car) can
  still be the one who alerted minutes later: that is what ADR-0022's `reopened` is for;
- its person was at most `link_within` from the alert's, counting the lag of a camera whose
  video arrives late only the way it can go (its real moment is earlier, never later);
- the model says "yes" (a few at most per alert, the most alike first).

Nothing here raises a level, alerts or suspects anyone: the link is information next to
an alert that already went out.

Pure: rows in, links out; the sightings, looks and the model's opinion come from
callbacks, so tests need no video and the service decides what is computed and cached.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from vidette.core.config import VidetteConfig
from vidette.db import EventRow
from vidette.incident.look import Look, similarity
from vidette.telegram.routing import alerting_verdict, said
from vidette.triage.track import Sighting, stored_sightings

Evidence = Literal["face", "look", "time"]
STRONG: frozenset[str] = frozenset({"face", "look"})
_RANK = {"face": 0, "look": 1, "time": 2}

SightingsFor = Callable[[EventRow], Awaitable[list[Sighting]]]
LookFor = Callable[[EventRow, list[Sighting]], Awaitable[Look | None]]
# The model's second opinion: (alert, its sure boxes, other event, its sure boxes, gap) →
# "yes" | "no" | "unsure" | "late" | "failed" | "no_model" | "no_crop"; only "yes" links
ConfirmFor = Callable[[EventRow, list[Sighting], EventRow, list[Sighting], float], Awaitable[str]]
MAX_CONFIRM = 3  # second opinions per alert, at most (the most alike first)
PASSING = frozenset({"passer_by"})  # the judge saw someone walk past: never "the same" by look


@dataclass(frozen=True)
class Link:
    event_id: str
    camera: str
    started_at: float
    moment: float  # when the person was first seen in it (else its start)
    gap_s: float  # its moment minus the alert's: negative = before the alert
    evidence: Evidence
    score: float | None  # the clothes' similarity, when it was compared
    state: str
    label: str | None
    level: str | None
    rationale: str | None
    approximate: bool  # its camera's video arrives late: its time is a guess
    # why the clothes did or did not make it "probably the same person" (None: not
    # considered): alert_unsure, person_unsure, passing, too_far, no_clothes, unlike, the
    # model's yes / no / unsure, late, failed, no_model, no_crop, not_asked
    check: str | None = None

    @property
    def same_person(self) -> bool:
        return self.evidence in STRONG

    def record(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "camera": self.camera,
            "at": round(self.moment, 2),
            "gap_s": round(self.gap_s, 1),
            "evidence": self.evidence,
            "score": self.score,
            "state": self.state,
            "label": self.label,
            "level": self.level,
            "rationale": self.rationale,
            "approximate": self.approximate,
            "check": self.check,
        }


def moment(row: EventRow) -> float:
    """When the event's person was first seen (the judge's or the track's), else its
    start."""
    timeline = (row.intent or {}).get("timeline")
    seen = timeline.get("person_seen") if isinstance(timeline, Mapping) else None
    if isinstance(seen, int | float) and row.started_at <= seen <= row.started_at + 3600:
        return float(seen)
    track = stored_sightings(row.intent)
    if track:
        return row.started_at + track[0].t
    return row.started_at


def face_keys(row: EventRow) -> set[str]:
    """What the face check recognized: enrolled people (`p:<id>`) and anonymous
    identities (`i:<number>`). Read leniently: a report of another version still says
    who it saw."""
    people = (row.intent or {}).get("people")
    seen = people.get("seen") if isinstance(people, Mapping) else None
    keys: set[str] = set()
    for face in seen if isinstance(seen, list) else []:
        if not isinstance(face, Mapping):
            continue
        if face.get("status") == "known" and face.get("person"):
            keys.add(f"p:{face['person']}")
        identity = face.get("identity")
        if isinstance(identity, Mapping) and isinstance(identity.get("id"), int):
            keys.add(f"i:{identity['id']}")
    return keys


def had_person(row: EventRow, threshold: float) -> bool:
    """A person in it by any account: the pre-filter's detector, the judge, faces."""
    intent = row.intent or {}
    triage = intent.get("triage")
    facts = triage.get("facts") if isinstance(triage, Mapping) else None
    person = facts.get("person") if isinstance(facts, Mapping) else None
    if isinstance(person, int | float) and person >= threshold:
        return True
    persons = alerting_verdict(row.intent, row.policy).get("persons")
    if isinstance(persons, int) and persons > 0:
        return True
    return bool(face_keys(row)) or bool(stored_sightings(intent))


def candidates(
    alert: EventRow, rows: list[EventRow], config: VidetteConfig
) -> list[EventRow]:
    """Other cameras' events with a person, within `link_within` of the alert's moment
    (a camera whose video arrives late is searched that much later too)."""
    within = config.incident.seconds("link_within")
    start, end = moment(alert) - within, (alert.ended_at or alert.started_at) + within
    threshold = config.understanding.triage.possible_person
    found = []
    for row in rows:
        if row.id == alert.id or row.camera == alert.camera:
            continue
        lag = config.cross_camera.lag_s(row.camera)
        began, ended = row.started_at - lag, row.ended_at or row.started_at
        if began > end or ended < start:
            continue
        if had_person(row, threshold):
            found.append(row)
    return found


def person_score(row: EventRow) -> float | None:
    """The pre-filter detector's best person score for the event, if it looked."""
    triage = (row.intent or {}).get("triage")
    facts = triage.get("facts") if isinstance(triage, Mapping) else None
    person = facts.get("person") if isinstance(facts, Mapping) else None
    return float(person) if isinstance(person, int | float) else None


def sure_boxes(sightings: list[Sighting], config: VidetteConfig) -> list[Sighting]:
    """The detector's boxes sure enough to read clothes from."""
    bar = config.incident.look_min_person
    return [s for s in sightings if s.score >= bar]


def sure_person(row: EventRow, boxes: list[Sighting], config: VidetteConfig) -> bool:
    """Whether the event surely had a person (`boxes`: its sure boxes, `sure_boxes`): the
    pre-filter's detector score reached `look_min_person`, or the judge, not abstaining,
    counted a person and a detector box reached that score. A judge's count alone vouches
    for someone in the frames, not for the box the clothes are read from (a cat the
    detector half took for a person was counted as one)."""
    score = person_score(row)
    if score is not None and score >= config.incident.look_min_person:
        return True
    verdict = alerting_verdict(row.intent, row.policy)
    persons = verdict.get("persons")
    counted = isinstance(persons, int) and persons >= 1 and not verdict.get("abstained")
    return counted and bool(boxes)


def walked_past(row: EventRow) -> bool:
    """The judge (not abstaining) said this event's person walked past and never
    approached: the judge's own account says they are not the one at the house."""
    verdict = alerting_verdict(row.intent, row.policy)
    return not verdict.get("abstained") and verdict.get("label") in PASSING


def near_enough(gap_s: float, alert: EventRow, row: EventRow, config: VidetteConfig) -> bool:
    """Whether the two people can have been at most `link_within` apart. A camera whose
    video arrives late (`cross_camera.lag_up_to`) stamps its moments up to that much
    after they happened, never before: its real moment lies between its stamp minus the
    lag and the stamp, so the lag only ever moves it earlier."""
    within = config.incident.seconds("link_within")
    lags = config.cross_camera
    low = gap_s - lags.lag_s(row.camera)  # the other camera's moment was earlier
    high = gap_s + lags.lag_s(alert.camera)  # ...or the alert's was
    nearest = 0.0 if low <= 0.0 <= high else min(abs(low), abs(high))
    return nearest <= within


@dataclass
class _Draft:
    row: EventRow
    gap_s: float
    evidence: Evidence = "time"
    score: float | None = None
    check: str | None = None
    boxes: tuple[Sighting, ...] = ()


async def find_links(
    alert: EventRow,
    rows: list[EventRow],
    config: VidetteConfig,
    *,
    sightings_for: SightingsFor,
    look_for: LookFor | None,
    confirm: ConfirmFor | None = None,
) -> list[Link]:
    """The links of an alert to the other cameras' events (module docstring), strongest
    evidence first, then by time."""
    settings = config.incident
    mine = face_keys(alert)
    at = moment(alert)
    alert_boxes: list[Sighting] | None = None  # worked out once, when first needed
    alert_sure = False
    alert_look: Look | None = None

    async def alert_side() -> None:
        nonlocal alert_boxes, alert_sure, alert_look
        if alert_boxes is not None:
            return
        alert_boxes = sure_boxes(await sightings_for(alert), config)
        alert_sure = sure_person(alert, alert_boxes, config)
        if alert_sure and alert_boxes and look_for is not None:
            alert_look = await look_for(alert, alert_boxes)

    async def by_look(draft: _Draft) -> None:
        row = draft.row
        if walked_past(row):
            draft.check = "passing"
            return
        if not near_enough(draft.gap_s, alert, row, config):
            draft.check = "too_far"
            return
        await alert_side()
        if not alert_sure:
            draft.check = "alert_unsure"
            return
        boxes = sure_boxes(await sightings_for(row), config)
        if not sure_person(row, boxes, config):
            draft.check = "person_unsure"
            return
        other = await look_for(row, boxes) if look_for is not None and boxes else None
        if alert_look is None or other is None:
            draft.check = "no_clothes"
            return
        draft.score = similarity(alert_look, other)
        grey = alert_look.grey or other.grey
        bar = settings.look_threshold_grey if grey else settings.look_threshold
        draft.check = "alike" if draft.score >= bar else "unlike"
        draft.boxes = tuple(boxes)

    drafts: list[_Draft] = []
    for row in candidates(alert, rows, config):
        draft = _Draft(row, moment(row) - at)
        if mine and mine & face_keys(row):
            draft.evidence = "face"
        elif (
            look_for is not None
            and settings.look
            and settings.neighbours_of(alert.camera, row.camera)
        ):
            await by_look(draft)
        drafts.append(draft)

    # the model's second opinion, the most alike first; anything but "yes" stays `time`
    alike = sorted((d for d in drafts if d.check == "alike"), key=lambda d: -(d.score or 0.0))
    for asked, draft in enumerate(alike):
        if confirm is None:
            draft.check = "no_model"
        elif asked >= MAX_CONFIRM:
            draft.check = "not_asked"
        else:
            draft.check = await confirm(
                alert, alert_boxes or [], draft.row, list(draft.boxes), draft.gap_s
            )
        if draft.check == "yes":
            draft.evidence = "look"

    links: list[Link] = []
    for draft in drafts:
        row = draft.row
        verdict = alerting_verdict(row.intent, row.policy)
        links.append(
            Link(
                event_id=row.id, camera=row.camera, started_at=row.started_at,
                moment=at + draft.gap_s, gap_s=draft.gap_s, evidence=draft.evidence,
                score=draft.score, state=row.state, label=verdict.get("label"),
                level=verdict.get("level"),
                rationale=said(verdict),  # never an error or abstain reason
                approximate=config.cross_camera.lag_s(row.camera) > 0, check=draft.check,
            )
        )  # fmt: skip
    return sorted(links, key=lambda link: (_RANK[link.evidence], link.moment))
