"""Only the household in view (ADR-0037): with `known_people: quiet`, an alert at any level,
critical included, goes to the digest when the face check is sure everyone present is
someone enrolled, and wakes as before at the first doubt: a stranger, a face nobody can
read, a familiar neighbour, a person the detector followed whose face never showed, a
judge that saw more people, a recognition close to the threshold, or a staged test. A
fake Bot API and a scripted judge stand in; nothing here touches the network. Names are
placeholders."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from test_household_vehicles import POLICY as VEHICLE_POLICY
from test_household_vehicles import recognised
from test_household_vehicles import verdict as vehicle_verdict
from test_people import enrolled, faces
from test_telegram import OWNER, alert, bot, event

from vidette import testmode
from vidette.core.config import PolicyConfig, VidetteConfig, VlmBackend
from vidette.core.events import InProcessEventBus
from vidette.core.incidents import Incident
from vidette.db import Database, EventRow
from vidette.eval.alerts import would_wake
from vidette.events.intake import EventIntake
from vidette.people.check import build_report
from vidette.people.quiet import MARGIN, floor, household_quiet
from vidette.people.report import PeopleReport
from vidette.preferences.guard import digest_bound
from vidette.testmode import TestMode
from vidette.verdicts.base import Case, PolicyText, Verdict
from vidette.verdicts.vehicles import apply_rule, household_only
from vidette.verdicts.worker import VerdictWorker

AT = datetime(2026, 1, 15, 22, 50).timestamp()  # late evening, at the street camera

LEVELS = {
    "critical": {
        "title": "критично",
        "wake": "always",
        "scenarios": {
            "door_or_gate_attempt": {"description": "tries a door or the gate",
                                     "title": "пытается открыть"},
            "car_tampering": "forces a car",
        },
    },
    "elevated": {
        "wake": "unless_known",
        "scenarios": {"person_at_house": "a person at the gate or a door"},
    },
    "none": {"wake": "never", "scenarios": {"passer_by": "walks past", "car_use": "uses a car"}},
}  # fmt: skip

QUIET = {"name": "home", "description": "A house.", "levels": LEVELS, "known_people": "quiet"}


def home(**extra: Any) -> PolicyConfig:
    return PolicyConfig.model_validate({**QUIET, **extra})


def person(
    n: int, name: str | None, score: float, tracks: list[int], **extra: Any
) -> dict[str, Any]:
    found: dict[str, Any] = {
        "n": n, "status": "known" if name else "unknown", "score": score, "frames": [n],
        "faces": 20, "by_track": 19, "face_px": 60, "tracks": tracks,
    }  # fmt: skip
    if name:
        found.update(person=name.lower(), name=name)
    found.update(extra)
    return found


QUIET_CONFIG = VidetteConfig.model_validate({"policies": [QUIET]})
ADA = person(1, "Ada", 0.58, [1])
BOB = person(2, "Bob", 0.55, [2])


def people(*seen: dict[str, Any], tracks: int | None = 2) -> dict[str, Any]:
    return {"version": 1, "checked_at": "2026-01-15T22:51:00+02:00", "engine": "fake",
            "threshold": 0.4, "enrolled": 2, "frames_checked": 24,
            "frames_with_readable_faces": 6, "unclear_frames": 18, "tracks": tracks,
            "seen": list(seen)}  # fmt: skip


def gate(*, persons: int | None = 2, **extra: Any) -> dict[str, Any]:
    """A late-evening verdict: two people at the street gate read as trying it."""
    return {"policy": "home", "alert": True, "label": "door_or_gate_attempt",
            "level": "critical", "persons": persons, "confidence": 0.5, **extra}  # fmt: skip


def why(record: dict[str, Any] | None) -> str | None:
    assert record is not None and record["by"] == "household"
    return record.get("kept")


# --- the rule ---------------------------------------------------------------------------------


def test_the_household_at_its_own_gate_goes_to_the_digest_however_critical() -> None:
    intent = {"people": people(ADA, BOB)}
    record = household_quiet(home(), gate(), intent)
    assert record == {
        "by": "household", "scenario": "door_or_gate_attempt", "level": "critical",
        "wake": "always", "people": 2, "score": 0.55,
    }, "the original level and the reason are kept on the event"  # fmt: skip
    assert digest_bound({"lowered": record}) == record, "the digest, not a wake-up"
    # a policy that only reports who was seen wakes as before
    assert household_quiet(home(known_people="judge"), gate(), intent) is None
    # without levels: an alert wakes like `unless_quiet`, and the rule caps it the same way
    plain = PolicyConfig(name="yard", description="Strangers.", known_people="quiet")
    alone = {"people": people(ADA, tracks=1)}
    found = household_quiet(plain, {"alert": True, "persons": 1}, alone)
    assert found is not None and "kept" not in found and found["wake"] == "unless_quiet"
    assert household_quiet(home(), gate(alert=False), intent) is None, "not an alert"


@pytest.mark.parametrize(
    ("intent", "verdict", "kept"),
    [
        # a stranger next to one of us
        ({"people": people(ADA, person(2, None, 0.31, [2]))}, gate(), "others"),
        # a face nobody can read, on a person nobody recognised
        ({"people": people(ADA, person(2, None, 0.0, [2], status="unclear"))}, gate(), "others"),
        # a familiar neighbour is not the household
        ({"people": people(ADA, person(2, None, 0.2, [2], identity={
            "id": 4, "status": "familiar", "at": AT, "first_seen": AT}))}, gate(), "others"),
        # the judge saw three people, two were recognised; or did not count; or saw nobody
        ({"people": people(ADA, BOB)}, gate(persons=3), "count"),
        ({"people": people(ADA, BOB)}, gate(persons=None), "count"),
        ({"people": people(ADA, BOB)}, gate(persons=0), "count"),
        # a person the detector followed whose face never showed
        ({"people": people(ADA, BOB, tracks=3)}, gate(), "tracks"),
        # no tracks: nobody can say who else was there
        ({"people": people(ADA, BOB, tracks=None)}, gate(), "tracks"),
        # a stranger's verdict the household-vehicles rule raised
        ({"people": people(ADA)}, gate(persons=1, vehicle_rule="stranger"), "raised"),
    ],
)  # fmt: skip
def test_anyone_else_or_any_doubt_still_wakes(
    intent: dict[str, Any], verdict: dict[str, Any], kept: str
) -> None:
    assert why(household_quiet(home(), verdict, intent)) == kept
    assert digest_bound({"lowered": household_quiet(home(), verdict, intent)}) is None


def test_nobody_recognised_is_not_asked_and_a_broken_report_wakes() -> None:
    stranger = {"people": people(person(1, None, 0.31, [1]), tracks=1)}
    assert household_quiet(home(), gate(persons=1), stranger) is None
    assert household_quiet(home(), gate(), {}) is None, "no face check"
    assert household_quiet(home(), gate(), {"people": {"error": "OSError: no clip"}}) is None
    broken = {"people": {"seen": [{"status": "known"}]}}
    assert household_quiet(home(), gate(), broken) is None


def test_a_borderline_recognition_wakes() -> None:
    assert pytest.approx(0.10) == MARGIN
    report = PeopleReport.model_validate(people(ADA))
    assert floor(report.seen[0], report) == pytest.approx(0.50)
    # the scores of the clip that started it: one frame each, a hair over 0.40
    real = {"people": people(person(1, "Ada", 0.41, [1]), person(2, "Bob", 0.409, [2]))}
    assert why(household_quiet(home(), gate(), real)) == "borderline"
    just_under = {"people": people(ADA, person(2, "Bob", 0.499, [2]))}
    assert why(household_quiet(home(), gate(), just_under)) == "borderline"
    at_floor = {"people": people(ADA, person(2, "Bob", 0.50, [2]))}
    assert why(household_quiet(home(), gate(), at_floor)) is None
    # Bob's own threshold, raised after a "not Bob": the margin is over his
    raised = person(2, "Bob", 0.52, [2], threshold=0.46)
    assert why(household_quiet(home(), gate(), {"people": people(ADA, raised)})) == "borderline"
    clear = person(2, "Bob", 0.56, [2], threshold=0.46)
    assert why(household_quiet(home(), gate(), {"people": people(ADA, clear)})) is None


def test_a_staged_test_wakes() -> None:
    staged = {"people": people(ADA, BOB), testmode.KEY: {"since": AT - 60, "until": AT + 840}}
    assert household_quiet(home(), gate(), staged) is None, "the household counts as strangers"
    ordinary = {"people": people(ADA, BOB)}
    assert why(household_quiet(home(), gate(), ordinary)) is None


def test_protected_scenarios_and_levels_keep_waking() -> None:
    intent = {"people": people(ADA, BOB)}
    assert why(household_quiet(home(), gate(), intent, protect=["door_or_gate_attempt"])) == (
        "protected"
    )
    assert why(household_quiet(home(), gate(), intent, protect=["critical"])) == "protected"


def test_the_car_rule_is_unchanged() -> None:
    # one of us at our own car is car_use, whatever the score: the vehicles rule reads
    # "recognised", not "recognised for sure" (ADR-0032), as before
    borderline = recognised().model_copy(
        update={"seen": [recognised().seen[0].model_copy(update={"score": 0.41})]}
    )
    assert household_only(borderline, 1)
    lowered = apply_rule(VEHICLE_POLICY, vehicle_verdict("car_tampering"), borderline, shown=True)
    assert (lowered.label, lowered.alert, lowered.vehicle_rule) == ("car_use", False, "household")
    # an unreadable face at our car is the stranger scenario, critical, and the household's
    # rule has nobody recognised to quiet it with
    stranger = PeopleReport.model_validate(people(person(1, None, 0.0, [1], status="unclear")))
    raised = apply_rule(VEHICLE_POLICY, vehicle_verdict("car_use"), stranger, shown=True)
    assert (raised.label, raised.vehicle_rule) == ("car_tampering", "stranger")
    record = {"policy": "home", **raised.model_dump(mode="json")}
    assert household_quiet(home(), record, {"people": stranger.model_dump(mode="json")}) is None


# --- the worker: after the judge, before calibration and preferences ---------------------------


@dataclass
class ScriptedJudge:
    verdict: Verdict
    seen: list[tuple[Case, PolicyText]] = field(default_factory=list)
    name: str = "vlm-local"
    description: str = "scripted"

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        self.seen.append((case, policy))
        return self.verdict


@dataclass
class FaceCheck:
    report: dict[str, Any]

    async def check(self, case: Case, crops: Any = None, persons: Any = None) -> PeopleReport:
        return PeopleReport.model_validate(self.report)


GATE = Verdict(alert=True, label="door_or_gate_attempt", level="critical", persons=2,
               confidence=0.9, rationale="Two people at the gate, one pulls it.")  # fmt: skip


async def _noop(_kind: str, _payload: dict[str, Any]) -> None:
    return None


async def judged(
    tmp_path: Path, report: dict[str, Any], *, test: bool = False, early: bool = False
) -> list[EventRow]:
    config = VidetteConfig.model_validate(
        {
            "storage": {"media_dir": str(tmp_path / "m"), "database": str(tmp_path / "v.db")},
            "policies": [QUIET],
        }
    )
    db = Database(config.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    intake = EventIntake(db, bus, media_dir=config.storage.media_dir)
    switch = TestMode(db, clock=lambda: AT)
    if test:
        await switch.start(15, chat=OWNER, thread=None)

    async def local() -> VlmBackend:
        return VlmBackend.local

    worker = VerdictWorker(
        config, bus, db, emit=_noop, backend=local, judges=lambda _b: ScriptedJudge(GATE),
        media_dir=config.storage.media_dir, clock=lambda: AT + 120,
        people=FaceCheck(report), test_mode=switch,
    )  # fmt: skip
    whole = Incident(source="clip-folder", source_id="clips/street-2250.mp4", camera="street",
                     started_at=AT, ended_at=AT + 90)  # fmt: skip
    rows = []
    if early:
        part = whole.model_copy(update={"partial": True})
        await intake.handle("incident.updated", part.model_dump(mode="json"))
        found = await worker.handle(part)
        assert found is not None
        rows.append(found)
    await intake.handle("incident.closed", whole.model_dump(mode="json"))
    found = await worker.handle(whole)
    assert found is not None and found.intent is not None
    rows.append(found)
    await db.close()
    return rows


async def test_the_worker_sends_the_household_to_the_digest_and_keeps_the_level(
    tmp_path: Path,
) -> None:
    [row] = await judged(tmp_path / "ours", people(ADA, BOB))
    assert row.state == "confirmed", "still an alert by its verdict, kept and searchable"
    assert row.intent is not None and row.intent["verdicts"][0]["level"] == "critical"
    assert row.intent["lowered"] == {
        "by": "household", "scenario": "door_or_gate_attempt", "level": "critical",
        "wake": "always", "people": 2, "score": 0.55,
    }  # fmt: skip
    assert would_wake(QUIET_CONFIG, row) == (False, "digest")

    [row] = await judged(tmp_path / "and-one", people(ADA, BOB, person(3, None, 0.3, [3]),
                                                      tracks=3))  # fmt: skip
    assert row.intent is not None and row.intent["lowered"]["kept"] == "others"
    assert would_wake(QUIET_CONFIG, row) == (True, "alert")

    [row] = await judged(tmp_path / "unsure", people(person(1, "Ada", 0.41, [1]),
                                                     person(2, "Bob", 0.409, [2])))  # fmt: skip
    assert row.intent is not None and row.intent["lowered"]["kept"] == "borderline"


async def test_in_a_test_the_worker_lets_the_household_wake(tmp_path: Path) -> None:
    [row] = await judged(tmp_path, people(ADA, BOB), test=True)
    assert row.state == "confirmed" and row.intent is not None
    assert testmode.KEY in row.intent and "lowered" not in row.intent
    assert row.intent["people"]["seen"][0]["name"] == "Ada", "the report is what was found"


async def test_an_early_window_of_only_the_household_waits_for_the_whole_clip(
    tmp_path: Path,
) -> None:
    early, whole = await judged(tmp_path / "ours", people(ADA, BOB), early=True)
    assert early.state == "observed", "no early wake-up for the household"
    assert whole.state == "confirmed" and whole.intent is not None
    assert whole.intent["lowered"]["by"] == "household" and "kept" not in whole.intent["lowered"]

    early, _whole = await judged(tmp_path / "doubt", people(ADA, BOB, tracks=3), early=True)
    assert early.state == "confirmed", "a doubt: a critical early window wakes as before"


# --- the bot: no wake-up, one line in the digest ----------------------------------------------


async def test_the_bot_wakes_nobody_and_the_digest_says_it_was_us(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    ours = household_quiet(home(), gate(), {"people": people(ADA, BOB)})
    quiet = await event(b, "20260115-225000", scenario="door_or_gate_attempt",
                        persons=2, people=people(ADA, BOB), extra={"lowered": ours})  # fmt: skip
    assert await alert(b, quiet) == [], "the digest, not a wake-up"
    unsure = household_quiet(home(), gate(), {"people": people(ADA, BOB, tracks=3)})
    b.clock[0] += 400  # past `collapse`
    woken = await event(b, "20260115-230000", scenario="door_or_gate_attempt",
                        persons=2, people=people(ADA, BOB, tracks=3),
                        extra={"lowered": unsure})  # fmt: skip
    [sent] = await alert(b, woken)
    assert sent.kind == "alert" and sent.chat_id == OWNER
    day = await b.service.day(OWNER)
    [item] = day.notable
    assert item.title == "door or gate attempt, свои: Ada, Bob (тревога не нужна)"
    assert "критично" not in item.title
    await b.db.close()


# --- the face check keeps each person's own threshold -----------------------------------------


def test_the_report_keeps_the_threshold_each_recognition_cleared(tmp_path: Path) -> None:
    store = enrolled(tmp_path, ava=4)
    store.reject("ava", 0.47, "clip:x")  # a stranger once matched Ava: her bar is 0.49
    report = build_report([faces("face:ava/a")], store.gallery(), engine="fake", threshold=0.4)
    [ava] = report.known
    assert ava.threshold == pytest.approx(0.49)
    assert floor(ava, report) == pytest.approx(0.59)
    assert ava.score >= 0.49
    # a report made before the threshold was kept falls back to the global one
    old = PeopleReport.model_validate(people(ADA))
    assert old.seen[0].threshold is None and floor(old.seen[0], old) == pytest.approx(0.5)
