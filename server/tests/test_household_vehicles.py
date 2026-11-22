"""The household's own vehicles (ADR-0032): what the judges are told, and the policy rule.

`understanding.household.vehicles` lists the household's vehicles; both judges hear their
descriptions on their cameras and say which one a person is at (`household_vehicle`). A
plate goes to a local model, and to a cloud judge only with `share_identities`, which also
shows each vehicle's reference photo in the labelled block before the scene (ADR-0030).
A policy's `household_vehicles` rule turns "a person at our car" into a scenario by who it
was: recognised by the face check as enrolled, or not. Every vehicle, plate and image here
is made up; no test talks to Anthropic.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from test_cloud_identities import crop, household
from test_cloud_judge import (
    KEY,
    PERSON,
    SAMPLE,
    StubAnthropic,
    claude_client,
    claude_endpoint,
    images,
    message,
    texts,
)

from vidette.core.config import (
    HouseholdConfig,
    VidetteConfig,
    VlmBackend,
    designed_feature_warnings,
    validate_config_text,
)
from vidette.eval.alerts import fingerprint
from vidette.eval.dataset import load_dataset
from vidette.people.report import IdentityBrief, PeopleReport, SeenPerson
from vidette.telegram.i18n import use
from vidette.telegram.text import AlertFacts, alert_text, vehicle_line
from vidette.verdicts.base import Case, LevelText, PolicyText, Verdict, policy_text
from vidette.verdicts.frames import frame_set, to_jpegs
from vidette.verdicts.vehicles import (
    HouseholdVehicles,
    apply_rule,
    household_only,
    vehicle_answer,
    vehicles_text,
)
from vidette.verdicts.vlm import levels_schema, vlm_judge
from vidette.verdicts.worker import verdict_record
from vidette.vlm.budget import MemoryLedger
from vidette.vlm.claude import ClaudeClient

AT = datetime(2026, 11, 20, tzinfo=UTC)
PLATE = "XX 0000"  # made up

POLICY = PolicyText(
    "home", "a house",
    levels=(
        LevelText("critical", True, (("car_damage", "a car is hit"),
                                     ("car_tampering", "someone forces a car"))),
        LevelText("elevated", True, (("person_at_house", "a person at the house"),)),
        LevelText("none", False, (("passer_by", "walks past"), ("car_use", "uses a car"),
                                  ("car_passing", "a car drives past"))),
    ),
    vehicle_rule=("car_tampering", "car_use"),
)  # fmt: skip


def vehicle_photo(path: Path, tag: str) -> Path:
    """A stand-in for a photo cut from a camera frame (not a real image: ffmpeg cannot
    read it, so it is sent as it is, like any .jpg without ffmpeg)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(crop(tag))
    return path


def vehicles(tmp_path: Path, *, cameras: Any = "all") -> list[dict[str, Any]]:
    return [
        {"id": "hatchback", "description": "white hatchback with a roof box", "plate": PLATE,
         "title": "white hatchback",
         "reference": str(vehicle_photo(tmp_path / "v" / "hatchback.jpg", "hatchback-photo")),
         "cameras": cameras},
        {"id": "pickup", "description": "dark-green pickup, black canopy",
         "reference": str(vehicle_photo(tmp_path / "v" / "pickup.jpg", "pickup-photo")),
         "cameras": ["front_door"]},
        {"id": "scooter", "description": "red scooter", "cameras": ["yard"]},
    ]  # fmt: skip


def config(tmp_path: Path, *, share: bool = False, people: bool = False) -> VidetteConfig:
    cloud: dict[str, Any] = {"preset": "anthropic", "api_key": KEY, "share_identities": share}
    data: dict[str, Any] = {
        "understanding": {
            "vlm": {"frames_per_call": 2, "cloud": cloud},
            "household": {"vehicles": vehicles(tmp_path)},
        },
        "policies": [
            {"name": "home", "description": "a house",
             "levels": {
                 "critical": {"wake": "always", "scenarios": {
                     "car_damage": "a car is hit", "car_tampering": "someone forces a car"}},
                 "none": {"wake": "never", "scenarios": {
                     "passer_by": "walks past", "car_use": "uses a car"}},
             },
             "household_vehicles": {"stranger": "car_tampering", "household": "car_use"}},
        ],
    }  # fmt: skip
    if people:
        data["people"] = {"enabled": True, "dir": str(tmp_path / "people")}
    return VidetteConfig.model_validate(data)


def recognised(*others: SeenPerson) -> PeopleReport:
    return PeopleReport(
        checked_at=AT, engine="test", threshold=0.4, enrolled=2, frames_checked=4,
        frames_with_readable_faces=1,
        seen=[SeenPerson(n=1, status="known", person="ada", name="Ada", score=0.6,
                         frames=[0], face_px=90), *others],
    )  # fmt: skip


UNCLEAR = SeenPerson(n=2, status="unclear", score=0.0, face_px=18)
NEIGHBOUR = SeenPerson(
    n=1, status="unknown", score=0.1,
    identity=IdentityBrief(id=4, status="familiar", at=AT.timestamp(), first_seen=AT.timestamp()),
)  # fmt: skip


def door_case(camera: str = "front_door", people: PeopleReport | None = None) -> Case:
    dataset = load_dataset(SAMPLE)
    entry = next(e for e in dataset.labels.entries if e.id == "door-handle-night")
    case = dataset.case(entry)
    incident = case.incident.model_copy(update={"camera": camera})
    return dataclasses.replace(case, incident=incident, people=people, triage=PERSON)


def answer(scenario: str, vehicle: int, *, subject: list[int] | None = None) -> Any:
    data = {"scenario": scenario, "description": "A person opens the white hatchback.",
            "persons": 1, "first_person_frame": 1,
            "subject_frames": [1] if subject is None else subject,
            "household_vehicle": vehicle, "confidence": 0.9}  # fmt: skip
    return lambda _params: message(data)


def local_client(stub: StubAnthropic) -> ClaudeClient:
    endpoint = claude_endpoint(api_key=KEY)
    return ClaudeClient(
        dataclasses.replace(endpoint, backend=VlmBackend.local), ledger=MemoryLedger(),
        sdk=stub.factory,
    )  # fmt: skip


def schema_of(params: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = params["output_config"]["format"]["schema"]
    return found


# --- config ------------------------------------------------------------------------------


def test_vehicles_parse_and_the_rule_names_scenarios_of_its_policy(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    household = cfg.understanding.household
    assert [v.id for v in household.vehicles_at("front_door")] == ["hatchback", "pickup"]
    assert [v.id for v in household.vehicles_at("yard")] == ["hatchback", "scooter"]
    assert household.vehicles[0].name == "white hatchback"
    assert household.vehicles[1].name == "dark-green pickup, black canopy"  # no title
    assert policy_text(cfg.policies[0]).vehicle_rule == ("car_tampering", "car_use")
    with pytest.raises(ValueError, match="used twice"):
        HouseholdConfig.model_validate(
            {"vehicles": [{"id": "a", "description": "abc"}, {"id": "a", "description": "def"}]}
        )
    data = cfg.model_dump(mode="json", exclude_none=True)
    data["policies"][0]["household_vehicles"] = {"stranger": "car_theft"}
    with pytest.raises(ValueError, match="'car_theft' is not a scenario of this policy"):
        VidetteConfig.model_validate(data)
    home = HouseholdConfig.model_validate(
        {"vehicles": [{"id": "a", "description": "abc", "reference": "~/x.jpg", "plate": " "}]}
    )
    assert home.vehicles[0].reference == Path("~/x.jpg").expanduser()
    assert home.vehicles[0].plate is None


def test_validate_says_what_the_vehicles_send_and_change(tmp_path: Path) -> None:
    said = " ".join(designed_feature_warnings(config(tmp_path)))
    assert "their descriptions (never a plate or a photo: share_identities is off)" in said
    assert "household_vehicles.household needs the face check" in said
    shared = " ".join(designed_feature_warnings(config(tmp_path, share=True, people=True)))
    assert "their descriptions, plates and 2 reference photo(s)" in shared
    assert "needs the face check" not in shared
    cfg = config(tmp_path)
    (tmp_path / "v" / "pickup.jpg").unlink()
    assert "'pickup': reference" in " ".join(designed_feature_warnings(cfg))
    plain = config(tmp_path).model_dump(mode="json", exclude_none=True)
    del plain["policies"][0]["household_vehicles"]
    assert "no policy has household_vehicles" in " ".join(
        designed_feature_warnings(VidetteConfig.model_validate(plain))
    )
    plain["understanding"]["household"] = {"vehicles": []}
    plain["policies"][0]["household_vehicles"] = {"stranger": "car_tampering"}
    assert "household_vehicles has no effect" in " ".join(
        designed_feature_warnings(VidetteConfig.model_validate(plain))
    )
    # the eval keeps replays with and without the vehicles apart
    assert fingerprint(config(tmp_path), judge="x") != fingerprint(
        VidetteConfig.model_validate(plain), judge="x"
    )


def test_a_policy_rule_without_levels_or_with_a_typo_is_refused() -> None:
    report = validate_config_text(
        "policies:\n  - name: home\n    description: a house\n"
        "    household_vehicles: {stranger: car_tampering}\n"
    )
    assert not report.valid and "none: add levels first" in " ".join(report.errors)


# --- what the judges are told ------------------------------------------------------------


def test_the_facts_line_numbers_the_vehicles_and_says_plates_only_when_allowed(
    tmp_path: Path,
) -> None:
    listed = config(tmp_path).understanding.household.vehicles_at("front_door")
    told = vehicles_text(listed, plates=True)
    assert told == (
        "The household's own vehicles (others are not theirs): 1: white hatchback with a "
        f"roof box, plate {PLATE}; 2: dark-green pickup, black canopy."
    )
    assert PLATE not in vehicles_text(listed, plates=False)
    assert vehicles_text([], plates=True) == ""
    assert vehicle_answer(2, listed) == "pickup"
    assert vehicle_answer(0, listed) is None and vehicle_answer(3, listed) is None
    assert vehicle_answer(True, listed) is None and vehicle_answer("1", listed) is None
    schema = levels_schema(POLICY, vehicles=True)
    assert schema["properties"]["household_vehicle"] == {"type": "integer"}
    assert schema["required"][-2:] == ["household_vehicle", "confidence"]
    assert "household_vehicle" not in levels_schema(POLICY)["properties"]


async def test_a_local_judge_hears_descriptions_and_plates_and_sees_no_vehicle_photo(
    tmp_path: Path,
) -> None:
    cfg = config(tmp_path, share=True)  # sharing is the cloud's switch: local is the same
    stub = StubAnthropic(answer("car_use", 1))
    judge = vlm_judge(cfg, VlmBackend.local, local_client(stub))
    verdict = await judge.judge(door_case(), POLICY)
    told = texts(stub.requests[0])
    assert "1: white hatchback with a roof box, plate " + PLATE in told
    assert "household_vehicle (number of the household vehicle a person touches" in told
    assert "household_vehicle" in schema_of(stub.requests[0])["required"]
    assert len(images(stub.requests[0])) == 2  # the clip's frames only
    assert "REFERENCE" not in told and b"photo" not in b"".join(images(stub.requests[0]))
    assert verdict.household_vehicle == "hatchback"


async def test_a_cloud_judge_hears_descriptions_only_unless_the_household_shares(
    tmp_path: Path,
) -> None:
    stub = StubAnthropic(answer("car_use", 2))
    judge = vlm_judge(config(tmp_path), VlmBackend.cloud, claude_client(stub))
    await judge.judge(door_case(), POLICY)
    told = texts(stub.requests[0])
    assert "1: white hatchback with a roof box; 2: dark-green pickup, black canopy." in told
    assert PLATE not in told and "REFERENCE" not in told
    assert len(images(stub.requests[0])) == 2
    sent = b"".join(images(stub.requests[0]))
    assert b"hatchback-photo" not in sent and b"pickup-photo" not in sent


async def test_shared_the_vehicle_photos_follow_the_faces_before_the_scene(
    tmp_path: Path,
) -> None:
    household(tmp_path / "people")  # Ada (2 crops) and Bob (1): the faces of ADR-0029
    cfg = config(tmp_path, share=True, people=True)
    stub = StubAnthropic(answer("car_use", 1))
    client = claude_client(stub, claude_endpoint(api_key=KEY, share_identities=True))
    judge = vlm_judge(cfg, VlmBackend.cloud, client)
    case = door_case(people=recognised())
    verdict = await judge.judge(case, POLICY)
    params = stub.requests[0]
    told = texts(params)
    assert f"plate {PLATE}" in told
    assert "After the face photos come 2 photo(s) of the household's own vehicles (1, 2)" in told
    assert told.index("After the face photos come") < told.index("Then come the scene's 2")
    chosen = await frame_set(case, 2, work_dir=tmp_path / "frames")
    clip = await to_jpegs(chosen.paths, max_side=client.endpoint.max_image_side)
    assert images(params) == [
        crop("ada-big"), crop("ada-mid"), crop("bob-1"),
        crop("hatchback-photo"), crop("pickup-photo"), *clip,
    ]  # fmt: skip
    order = [
        b["text"] if b["type"] == "text" else "<image>" for b in params["messages"][0]["content"]
    ]
    pictures = order[order.index("<image>") - 1 :]
    assert [p.split("\n")[-1] for p in pictures[::2]] == [
        "Reference photo 1 of 5: Ada (not in the scene; never count as a person present)",
        "Reference photo 2 of 5: Ada (not in the scene; never count as a person present)",
        "Reference photo 3 of 5: Bob (not in the scene; never count as a person present)",
        "Reference photo 4 of 5: household vehicle 1, white hatchback with a roof box (taken "
        "earlier, not in the scene)",
        "Reference photo 5 of 5: household vehicle 2, dark-green pickup, black canopy (taken "
        "earlier, not in the scene)",
        "Scene frame 1 of 2", "Scene frame 2 of 2",
    ]  # fmt: skip
    assert pictures[6].startswith("REFERENCE PHOTOS of the household's own vehicles")
    assert verdict.images_sent == 7
    assert verdict.household_vehicle == "hatchback" and verdict.label == "car_use"


async def test_shared_without_faces_the_vehicle_photos_stand_alone(tmp_path: Path) -> None:
    cfg = config(tmp_path, share=True)  # known people off: no face to share
    stub = StubAnthropic(answer("passer_by", 0))
    client = claude_client(stub, claude_endpoint(api_key=KEY, share_identities=True))
    await vlm_judge(cfg, VlmBackend.cloud, client).judge(door_case(), POLICY)
    told = texts(stub.requests[0])
    assert "Reference photos: before the scene come 2 photo(s) of the household's own" in told
    assert "persons (different people in the scene frames only, never the reference" in told
    assert images(stub.requests[0])[:2] == [crop("hatchback-photo"), crop("pickup-photo")]
    # another camera: only the vehicles that stand there, numbered for it
    street = StubAnthropic(answer("passer_by", 0))
    client = claude_client(street, claude_endpoint(api_key=KEY, share_identities=True))
    await vlm_judge(cfg, VlmBackend.cloud, client).judge(door_case("street"), POLICY)
    told = texts(street.requests[0])
    assert "pickup" not in told and "1: white hatchback with a roof box" in told
    assert "Reference photo 1 of 1: household vehicle 1, white hatchback" in told
    assert len(images(street.requests[0])) == 3
    # a camera where none of them stands: no line, no photo, no question about them
    data = cfg.model_dump(mode="json", exclude_none=True)
    data["understanding"]["household"]["vehicles"][0]["cameras"] = ["front_door"]
    other = StubAnthropic(answer("passer_by", 0))
    client = claude_client(other, claude_endpoint(api_key=KEY, share_identities=True))
    judge = vlm_judge(VidetteConfig.model_validate(data), VlmBackend.cloud, client)
    await judge.judge(door_case("street"), POLICY)
    told = texts(other.requests[0])
    assert "own vehicles" not in told and "household_vehicle" not in told
    assert "household_vehicle" not in schema_of(other.requests[0])["properties"]
    assert len(images(other.requests[0])) == 2


async def test_a_missing_photo_is_left_out_and_never_fails_the_verdict(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = config(tmp_path)
    (tmp_path / "v" / "pickup.jpg").unlink()
    vehicles_ = HouseholdVehicles(cfg.understanding.household)
    found = await vehicles_.references(cfg.understanding.household.vehicles_at("front_door"))
    assert [(r.number, r.jpeg) for r in found] == [(1, crop("hatchback-photo"))]
    await vehicles_.references(cfg.understanding.household.vehicles_at("front_door"))
    assert sum("pickup.jpg" in r.getMessage() for r in caplog.records) == 1  # logged once


# --- the policy rule ---------------------------------------------------------------------


def verdict(label: str, *, persons: int = 1, vehicle: str | None = "hatchback") -> Verdict:
    level = POLICY.scenario_level(label)
    return Verdict(
        alert=level is not None and level.alerts, label=label,
        level=None if level is None else level.name, persons=persons, confidence=0.9,
        household_vehicle=vehicle,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("people", "persons"),
    [
        (None, 1),  # no face check
        (PeopleReport(checked_at=AT, engine="t", threshold=0.4, enrolled=2, frames_checked=4,
                      seen=[UNCLEAR]), 1),  # a face too small to tell
        (recognised(UNCLEAR), 1),  # one of us and a face nobody can read
        (recognised(), 2),  # one of us recognised, the judge saw two people
        (PeopleReport(checked_at=AT, engine="t", threshold=0.4, enrolled=2, frames_checked=4,
                      seen=[NEIGHBOUR]), 1),  # a familiar neighbour is not the household
    ],
)  # fmt: skip
def test_anyone_not_recognised_at_our_vehicle_is_the_stranger_scenario(
    people: PeopleReport | None, persons: int
) -> None:
    assert not household_only(people, persons)
    ruled = apply_rule(POLICY, verdict("car_use", persons=persons), people, shown=True)
    assert (ruled.label, ruled.level, ruled.alert) == ("car_tampering", "critical", True)
    assert (ruled.vehicle_rule, ruled.named) == ("stranger", "car_use")
    other = apply_rule(POLICY, verdict("other", persons=persons), people, shown=True)
    assert other.label == "car_tampering" and other.named == "other"


def test_the_household_using_its_own_vehicle_is_the_household_scenario() -> None:
    ada = recognised()
    assert household_only(ada, 1)
    lowered = apply_rule(POLICY, verdict("car_tampering"), ada, shown=True)
    assert (lowered.label, lowered.level, lowered.alert) == ("car_use", "none", False)
    assert (lowered.vehicle_rule, lowered.named) == ("household", "car_tampering")
    kept = apply_rule(POLICY, verdict("car_use"), ada, shown=True)
    assert (kept.label, kept.vehicle_rule, kept.named) == ("car_use", "household", None)
    # what the policy alerts on besides the car still counts whoever does it
    hit = apply_rule(POLICY, verdict("car_damage"), ada, shown=True)
    assert hit.label == "car_damage" and hit.alert


def test_the_rule_never_lowers_raises_without_a_frame_or_reads_an_abstention() -> None:
    stranger = None
    hit = apply_rule(POLICY, verdict("car_damage"), stranger, shown=True)
    assert (hit.label, hit.vehicle_rule, hit.named) == ("car_damage", "stranger", None)
    unshown = apply_rule(POLICY, verdict("car_use"), stranger, shown=False)
    assert unshown.label == "car_use" and unshown.vehicle_rule is None
    unsure = Verdict(alert=False, abstained=True, household_vehicle="hatchback")
    assert apply_rule(POLICY, unsure, stranger, shown=True) == unsure
    # other cars, or no vehicle of ours: as before (secondary)
    passing = verdict("car_passing", persons=0, vehicle=None)
    assert apply_rule(POLICY, passing, stranger, shown=True) == passing
    # a policy without the rule only keeps which vehicle it was
    plain = dataclasses.replace(POLICY, vehicle_rule=None)
    assert apply_rule(plain, verdict("car_use"), stranger, shown=True).label == "car_use"
    # no household scenario: the household's verdict stays as the judge said
    only_stranger = dataclasses.replace(POLICY, vehicle_rule=("car_tampering", None))
    same = apply_rule(only_stranger, verdict("car_tampering"), recognised(), shown=True)
    assert same.label == "car_tampering" and same.vehicle_rule == "household"


def test_nobody_counted_is_no_stranger_at_our_vehicle() -> None:
    """ADR-0038: a cat on the bonnet, our own car driving off with nobody in view."""
    for said in ("animal", "car_passing", "car_use", "other"):
        kept = apply_rule(POLICY, verdict(said, persons=0), None, shown=True)
        assert (kept.label, kept.vehicle_rule, kept.named) == (said, "nobody", None)
        assert not kept.alert
    # someone the judge did not count (no answer) is still read as a stranger
    unknown = verdict("car_use").model_copy(update={"persons": None})
    assert apply_rule(POLICY, unknown, None, shown=True).label == "car_tampering"
    # the judge's own critical scenario is never touched
    hit = apply_rule(POLICY, verdict("car_damage", persons=0), None, shown=True)
    assert hit.label == "car_damage" and hit.alert


def local(hour: int, minute: int = 0) -> float:
    return datetime(2026, 11, 21, hour, minute).timestamp()  # local time, as the rule reads


def test_walking_past_our_vehicle_stands_by_day_and_wakes_at_night() -> None:
    """ADR-0038: the judge's own "walked past" in the rule's trust hours."""
    policy = dataclasses.replace(
        POLICY, vehicle_trust=("passer_by", "car_passing"), vehicle_trust_hours=(7 * 60, 17 * 60)
    )
    day = apply_rule(policy, verdict("passer_by"), None, shown=True, at=local(11, 46))
    assert (day.label, day.alert, day.vehicle_rule) == ("passer_by", False, "trusted")
    night = apply_rule(policy, verdict("passer_by"), None, shown=True, at=local(20, 10))
    assert (night.label, night.alert, night.named) == ("car_tampering", True, "passer_by")
    edge = apply_rule(policy, verdict("passer_by"), None, shown=True, at=local(17, 0))
    assert edge.label == "car_tampering", "the window's end is not in it"
    # opening, loading, getting in: not trusted, raised at any hour
    use = apply_rule(policy, verdict("car_use"), None, shown=True, at=local(11, 46))
    assert (use.label, use.vehicle_rule) == ("car_tampering", "stranger")
    # an unknown time is not trusted
    assert apply_rule(policy, verdict("passer_by"), None, shown=True).label == "car_tampering"
    # without hours the reading stands at any hour
    always = dataclasses.replace(policy, vehicle_trust_hours=None)
    late = apply_rule(always, verdict("passer_by"), None, shown=True, at=local(23))
    assert late.label == "passer_by" and late.vehicle_rule == "trusted"
    # recognised household: as before
    ours = apply_rule(policy, verdict("passer_by"), recognised(), shown=True, at=local(23))
    assert ours.vehicle_rule == "household"


def test_trust_names_scenarios_of_the_policy_and_never_the_stranger_one(tmp_path: Path) -> None:
    def with_rule(**rule: Any) -> VidetteConfig:
        policy = {
            "name": "home", "description": "a house",
            "levels": {
                "critical": {"wake": "always", "scenarios": {"car_tampering": "forces a car"}},
                "none": {"wake": "never", "scenarios": {"passer_by": "walks past",
                                                        "car_use": "uses a car"}},
            },
            "household_vehicles": {"stranger": "car_tampering", "household": "car_use", **rule},
        }  # fmt: skip
        return VidetteConfig.model_validate({"policies": [policy]})

    cfg = with_rule(trust=["passer_by"], trust_hours="07:00-17:00")
    text = policy_text(cfg.policies[0])
    assert text.vehicle_trust == ("passer_by",) and text.vehicle_trust_hours == (420, 1020)
    with pytest.raises(ValueError, match="not a scenario"):
        with_rule(trust=["walks_by"])
    with pytest.raises(ValueError, match="stranger scenario"):
        with_rule(trust=["car_tampering"])
    with pytest.raises(ValueError, match="22:00-07:00"):
        with_rule(trust=["passer_by"], trust_hours="day")


async def test_the_judge_applies_the_rule_to_its_answer(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    # an unreadable face at our car: ordinary use is not assumed ours
    stub = StubAnthropic(answer("car_use", 1))
    judge = vlm_judge(cfg, VlmBackend.cloud, claude_client(stub))
    alert = await judge.judge(door_case(people=recognised(UNCLEAR)), POLICY)
    assert (alert.label, alert.alert, alert.named) == ("car_tampering", True, "car_use")
    # one of us, recognised: no alert
    home = await judge.judge(door_case(people=recognised()), POLICY)
    assert (home.label, home.alert, home.vehicle_rule) == ("car_use", False, "household")
    # the judge pointed at no frame of its subject: no alert made from it
    unshown = vlm_judge(cfg, VlmBackend.cloud, claude_client(StubAnthropic(
        answer("car_use", 1, subject=[]))))  # fmt: skip
    quiet = await unshown.judge(door_case(), POLICY)
    assert quiet.label == "car_use" and not quiet.alert
    # someone at a vehicle that is not ours (0): as before
    other = vlm_judge(cfg, VlmBackend.cloud, claude_client(StubAnthropic(answer("car_use", 0))))
    plain = await other.judge(door_case(), POLICY)
    assert plain.label == "car_use" and plain.household_vehicle is None


# --- what is kept and shown --------------------------------------------------------------


def test_the_record_and_the_alert_say_which_vehicle_and_why(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    ruled = apply_rule(POLICY, verdict("car_use"), None, shown=True)
    record = verdict_record(cfg.policies[0], ruled)
    assert record["household_vehicle"] == "hatchback"
    assert (record["vehicle_rule"], record["named"], record["alert"]) == (
        "stranger", "car_use", True,
    )  # fmt: skip
    assert "household_vehicle" not in verdict_record(cfg.policies[0], verdict("x", vehicle=None))
    use("en")
    line = vehicle_line("white hatchback", "stranger")
    assert line == "Our vehicle: white hatchback · the person is not recognised as one of us"
    ours = vehicle_line("white hatchback", "household")
    assert ours == "Our vehicle: white hatchback · one of us"
    assert vehicle_line(None, "stranger") is None
    text = alert_text(
        AlertFacts(camera="Front door", started_at=AT.timestamp(), level_rank=0,
                   level_title="critical", description="A person opens the hatchback.",
                   who="no face found", vehicle=line),
        now=AT.timestamp(),
    )  # fmt: skip
    assert "🚗 Our vehicle: white hatchback" in text
    use("ru")
    try:
        assert vehicle_line("белый хэтчбек", "stranger") == (
            "Наша машина: белый хэтчбек · человек не узнан как свой"
        )
    finally:
        use("en")
