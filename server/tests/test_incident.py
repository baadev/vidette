"""What happened across cameras (ADR-0022): the links of an alert to the other cameras,
incident mode in serve, what the alert and the digest say, and the assistant's answers."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_incident_policy import POLICY

from vidette.core.config import VidetteConfig
from vidette.core.events import InProcessEventBus
from vidette.db import Database, EventRow
from vidette.incident.confirm import SYSTEM_PROMPT, crop_box, opinion_of, question
from vidette.incident.link import ConfirmFor, find_links, near_enough, sure_boxes, sure_person
from vidette.incident.look import Look, similarity
from vidette.incident.mode import read_incident
from vidette.incident.service import IncidentService
from vidette.triage.track import Sighting, stored_sightings

T0 = time.time() - 600



def config(tmp_path: Path, **incident: Any) -> VidetteConfig:
    return VidetteConfig.model_validate(
        {
            "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
            "clip_folders": [
                {"path": str(tmp_path / "a"), "camera": "door"},
                {"path": str(tmp_path / "b"), "camera": "street"},
                {"path": str(tmp_path / "c"), "camera": "yard"},
            ],
            "policies": [POLICY],
            "incident": incident,
        }
    )


# --- links to the other cameras -----------------------------------------------------------


async def an_event(
    db: Database,
    event_id: str,
    camera: str,
    at: float,
    *,
    state: str = "dismissed",
    label: str = "passer_by",
    level: str | None = "none",
    identity: int | None = None,
    clip: str | None = None,
    person: float = 0.9,
    persons: int = 1,
    judged: bool = True,
    boxes: list[list[float]] | None = None,
    seen_after: float = 1.0,
    length: float = 30.0,
) -> EventRow:
    seen = []
    if identity is not None:
        seen.append({"n": 1, "status": "unknown", "score": 0.2, "identity": {"id": identity}})
    intent: dict[str, Any] = {
        "people": {"version": 1, "checked_at": "2026-11-17T19:00:00+02:00", "engine": "t",
                   "threshold": 0.4, "enrolled": 0, "seen": seen},
        "timeline": {"person_seen": at + seen_after},
        "triage": {"facts": {"person": person},
                   "observed": {"persons": boxes if boxes is not None else []}},
    }  # fmt: skip
    if judged:
        intent["verdicts"] = [
            {"policy": "home", "label": label, "level": level, "persons": persons,
             "alert": state == "confirmed", "rationale": f"{camera}: {label}"}
        ]  # fmt: skip
    await db.insert_event(
        event_id, camera, at, state, [], [], {}, ended_at=at + length, source="clip-folder",
        source_ref=event_id, clip_path=clip, intent=intent, policy="home",
    )  # fmt: skip
    row = await db.get_event(event_id)
    assert row is not None
    return row


LOOKS = {
    "dark": Look(hue=(), value=(0.7, 0.2, 0.1, 0, 0, 0), grey=False, frames=2),
    "dark2": Look(hue=(), value=(0.68, 0.22, 0.1, 0, 0, 0), grey=False, frames=2),
    "white": Look(hue=(), value=(0, 0, 0, 0.1, 0.2, 0.7), grey=False, frames=2),
}


BOX = [0.4, 0.3, 0.1, 0.4]  # a person a third of the frame tall: clothes to read


def sure(score: float = 0.9, at: float = 1.0) -> list[float]:
    return [at, score, *BOX]


async def sightings(row: EventRow) -> list[Sighting]:
    return stored_sightings(row.intent)


def yes_to(answer: str, asked: list[tuple[str, str]] | None = None) -> ConfirmFor:
    """The model's second opinion, always `answer`; who was asked goes to `asked`."""

    async def confirm(
        alert: EventRow, _a: list[Sighting], row: EventRow, boxes: list[Sighting], _gap: float
    ) -> str:
        assert boxes and all(b.score >= 0.65 for b in boxes), "only sure boxes are compared"
        if asked is not None:
            asked.append((alert.id, row.id))
        return answer

    return confirm


async def test_the_strongest_evidence_links_each_other_cameras_event(tmp_path: Path) -> None:
    cfg = config(tmp_path, look=True, look_threshold=0.9)
    db = Database(cfg.storage.database)
    await db.connect()
    alert = await an_event(db, "street", "street", T0 + 60, state="confirmed",
                           label="door_or_gate_attempt", level="critical", identity=7,
                           boxes=[sure()])  # fmt: skip
    face = await an_event(db, "yard", "yard", T0 + 30, identity=7)
    look = await an_event(db, "door", "door", T0, state="observed", judged=False,
                          boxes=[sure()])  # fmt: skip
    other = await an_event(db, "door2", "door", T0 + 20, state="observed", judged=False,
                           boxes=[sure()])  # fmt: skip
    nobody = await an_event(db, "door3", "door", T0 + 40, person=0.0, persons=0)
    far = await an_event(db, "yard-far", "yard", T0 - 900)
    rows = [alert, face, look, other, nobody, far]
    looks = {"street": "dark", "door": "dark2", "door2": "white"}

    async def look_for(row: EventRow, _s: list[Sighting]) -> Look | None:
        return LOOKS[looks[row.id]] if row.id in looks else None

    asked: list[tuple[str, str]] = []
    links = await find_links(alert, rows, cfg, sightings_for=sightings, look_for=look_for,
                             confirm=yes_to("yes", asked))  # fmt: skip
    assert [(link.event_id, link.evidence) for link in links] == [
        ("yard", "face"), ("door", "look"), ("door2", "time")
    ], "no person, or minutes away: not linked"
    assert asked == [("street", "door")], "the model is asked only about the alike clothes"
    assert links[1].score is not None and links[1].score >= 0.9 and links[1].check == "yes"
    assert links[1].gap_s == pytest.approx(-60.0)
    assert links[2].check == "unlike" and links[2].record()["check"] == "unlike"
    assert similarity(LOOKS["dark"], LOOKS["white"]) < 0.5
    plain = await find_links(alert, rows, config(tmp_path), sightings_for=sightings,
                             look_for=look_for)  # fmt: skip
    assert [link.evidence for link in plain] == ["face", "time", "time"], "off by default"
    unasked = await find_links(alert, rows, cfg, sightings_for=sightings, look_for=look_for)
    assert [(link.evidence, link.check) for link in unasked][1] == ("time", "no_model"), (
        "without the model's yes, clothes alone never say the same person"
    )
    await db.close()


# --- 19.11: an animal the detector half took for a person "matched" a passer-by -------------


async def a_case(
    tmp_path: Path,
    *,
    alert_person: float,
    alert_boxes: list[list[float]],
    other_state: str = "dismissed",
    other_label: str = "passer_by",
    other_judged: bool = True,
    other_before_s: float = 260.0,
) -> tuple[VidetteConfig, Database, EventRow, list[EventRow]]:
    """A yard alert and a door event before it (the door's video arrives up to 2 min
    late; its clip runs on long after its person): the shape of the 19.11 alert."""
    cfg = config(tmp_path, look=True, link_within="3m")
    cfg = cfg.model_copy(
        update={"cross_camera": cfg.cross_camera.model_copy(update={"lag_up_to": {"door": "2m"}})}
    )
    db = Database(cfg.storage.database)
    await db.connect()
    alert_at = T0 + 400.0
    alert = await an_event(db, "alert", "yard", alert_at, state="confirmed",
                           label="person_at_house", level="elevated", person=alert_person,
                           persons=1, boxes=alert_boxes, seen_after=97.0, length=120.0)  # fmt: skip
    seen = alert_at + 97.0 - other_before_s
    other = await an_event(db, "other", "door", seen - 2.0, state=other_state,
                           label=other_label, level="none", person=0.75, persons=2,
                           judged=other_judged, boxes=[sure(0.83, 5.0), sure(0.79, 7.0)],
                           seen_after=2.0, length=118.0)  # fmt: skip
    return cfg, db, alert, [alert, other]


async def same_clothes(_row: EventRow, _s: list[Sighting]) -> Look | None:
    return LOOKS["dark"]  # identical colours: similarity 1.0, above any bar


async def test_a_weak_person_alert_is_never_the_same_person_as_a_passer_by(
    tmp_path: Path,
) -> None:
    # the alert's detector: 0.476 on its frames, 0.602 at best on its dense track; the judge
    # counted one person (it was an animal); the other event: a passer-by 260 s before
    cfg, db, alert, rows = await a_case(
        tmp_path, alert_person=0.476, alert_boxes=[sure(0.453, 98.0), sure(0.602, 103.0)]
    )
    asked: list[tuple[str, str]] = []
    links = await find_links(alert, rows, cfg, sightings_for=sightings,
                             look_for=same_clothes, confirm=yes_to("yes", asked))  # fmt: skip
    assert [(link.event_id, link.evidence) for link in links] == [("other", "time")]
    assert not [link for link in links if link.same_person]
    assert links[0].gap_s == pytest.approx(-260.0) and links[0].check == "passing"
    assert asked == [], "nothing reached the model"
    await db.close()


@pytest.mark.parametrize(
    ("alert_person", "other_before_s", "other_judged", "check"),
    [
        (0.476, 60.0, False, "alert_unsure"),  # the alert's own person is unsure
        (0.9, 260.0, False, "too_far"),  # 260 s > 3 min: the door's lag only makes it earlier
        (0.9, 60.0, True, "passing"),  # the judge saw a passer-by walk past
    ],
)
async def test_each_rule_alone_holds_back_the_clothes(
    tmp_path: Path, alert_person: float, other_before_s: float, other_judged: bool, check: str
) -> None:
    cfg, db, alert, rows = await a_case(
        tmp_path, alert_person=alert_person, alert_boxes=[sure(alert_person, 103.0)],
        other_state="dismissed" if other_judged else "observed", other_judged=other_judged,
        other_before_s=other_before_s,
    )  # fmt: skip
    asked: list[tuple[str, str]] = []
    links = await find_links(alert, rows, cfg, sightings_for=sightings,
                             look_for=same_clothes, confirm=yes_to("yes", asked))  # fmt: skip
    assert [(link.evidence, link.check) for link in links] == [("time", check)]
    assert asked == []
    await db.close()


@pytest.mark.parametrize(("answer", "evidence"), [("yes", "look"), ("no", "time"),
                                                  ("unsure", "time"), ("late", "time"),
                                                  ("failed", "time")])  # fmt: skip
async def test_a_sure_person_nearby_is_the_same_only_when_the_model_says_yes(
    tmp_path: Path, answer: str, evidence: str
) -> None:
    cfg, db, alert, rows = await a_case(
        tmp_path, alert_person=0.9, alert_boxes=[sure(0.9, 103.0)], other_state="observed",
        other_judged=False, other_before_s=60.0,
    )  # fmt: skip
    asked: list[tuple[str, str]] = []
    links = await find_links(alert, rows, cfg, sightings_for=sightings,
                             look_for=same_clothes, confirm=yes_to(answer, asked))  # fmt: skip
    assert [(link.evidence, link.check) for link in links] == [(evidence, answer)]
    assert links[0].same_person is (answer == "yes") and asked == [("alert", "other")]
    await db.close()


async def test_a_person_the_judge_let_pass_at_a_car_can_still_be_the_same(tmp_path: Path) -> None:
    # ADR-0022's case: judged ordinary on one camera, the alert on the next a minute later
    cfg, db, alert, rows = await a_case(
        tmp_path, alert_person=0.9, alert_boxes=[sure(0.9, 103.0)], other_label="car_use",
        other_before_s=60.0,
    )  # fmt: skip
    links = await find_links(alert, rows, cfg, sightings_for=sightings,
                             look_for=same_clothes, confirm=yes_to("yes"))  # fmt: skip
    assert [(link.evidence, link.state) for link in links] == [("look", "dismissed")]
    await db.close()


def test_a_sure_person_needs_the_detector_not_only_the_judge(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    box = Sighting(1.0, 0.7, (0.4, 0.3, 0.1, 0.4))
    weak = Sighting(1.0, 0.602, (0.4, 0.3, 0.1, 0.4))

    def row(person: float | None, persons: int, abstained: bool = False) -> EventRow:
        intent: dict[str, Any] = {
            "verdicts": [{"policy": "home", "persons": persons, "abstained": abstained}]
        }
        if person is not None:
            intent["triage"] = {"facts": {"person": person}}
        return EventRow(id="e", camera="door", started_at=T0, ended_at=None,
                        state="confirmed", kinds=[], zones=[], geometry={}, summary=None,
                        intent=intent, policy="home", feedback=None, snapshot_path=None,
                        clip_path=None)  # fmt: skip

    assert cfg.incident.look_min_person == 0.65
    assert sure_person(row(0.7, 0), [], cfg), "the detector alone, when sure"
    assert sure_person(row(0.476, 1), [box], cfg), "the judge's count and a sure box"
    assert not sure_person(row(0.476, 1), [], cfg), "the judge's count alone vouches for no box"
    assert sure_boxes([weak, box], cfg) == [box]
    assert not sure_person(row(None, 1, abstained=True), [box], cfg)
    assert not sure_person(row(0.5, 0), [box], cfg)


def test_a_late_cameras_lag_only_moves_its_moment_earlier(tmp_path: Path) -> None:
    cfg = config(tmp_path, link_within="3m")
    cfg = cfg.model_copy(
        update={"cross_camera": cfg.cross_camera.model_copy(update={"lag_up_to": {"door": "2m"}})}
    )

    def row(camera: str) -> EventRow:
        return EventRow(id=camera, camera=camera, started_at=T0, ended_at=None,
                        state="observed", kinds=[], zones=[], geometry={}, summary=None,
                        intent={}, policy=None, feedback=None, snapshot_path=None,
                        clip_path=None)  # fmt: skip

    yard, door = row("yard"), row("door")
    assert not near_enough(-260.0, yard, door, cfg), "before the alert: only further before"
    assert near_enough(-170.0, yard, door, cfg)
    assert near_enough(290.0, yard, door, cfg), "stamped 290 s after: really 170 to 290 s"
    assert not near_enough(310.0, yard, door, cfg)
    assert near_enough(-290.0, door, yard, cfg), "the alert's own lag counts the other way"
    assert not near_enough(-190.0, yard, row("street"), cfg), "no lag: the gap as it is"


async def test_neighbours_limit_the_clothes_cue(tmp_path: Path) -> None:
    cfg = config(tmp_path, neighbours={"street": ["yard"]})
    assert cfg.incident.neighbours_of("yard", "street") and not cfg.incident.neighbours_of(
        "street", "door"
    )
    with pytest.raises(ValueError, match=r"incident\.neighbours"):
        config(tmp_path, neighbours={"street": ["not a camera!"]})


async def test_an_alert_starts_incident_mode_and_stores_its_links(tmp_path: Path) -> None:
    cfg = config(tmp_path, look=False)
    db = Database(cfg.storage.database)
    await db.connect()
    now = time.time()
    alert = await an_event(db, "street", "street", now - 30, state="confirmed",
                           label="door_or_gate_attempt", level="critical", identity=7)
    await an_event(db, "yard", "yard", now - 90, identity=7)
    service = IncidentService(cfg, db, InProcessEventBus(), clock=lambda: now)
    first, second = await asyncio.gather(service.for_alert(alert), service.for_alert(alert))
    assert first is second and first is not None, "the work is done once per alert"
    assert [link.evidence for link in first.links] == ["face"]
    stored = await db.get_event("street")
    assert stored is not None and stored.intent is not None
    assert stored.intent["incident"]["role"] == "alert"
    assert stored.intent["incident"]["links"][0]["event_id"] == "yard"
    linked = await db.get_event("yard")
    assert linked is not None and linked.intent is not None
    record = linked.intent["incident"]
    assert record["role"] == "linked" and record["alert"] == "street" and record["reopened"]
    mode = read_incident(service.mode_path)
    assert mode is not None and mode.event_id == "street" and mode.until == now + 600
    assert service.active(now + 60) is not None and service.active(now + 700) is None
    context = service.context("yard", now + 60)
    assert context is not None and "camera street alerted (door_or_gate_attempt)" in context
    await db.close()


async def test_an_early_alert_the_whole_clip_dismissed_ends_its_incident_mode(
    tmp_path: Path,
) -> None:
    """ADR-0038: no incident to keep evidence of; one another alert shares is kept."""
    cfg = config(tmp_path, look=False)
    db = Database(cfg.storage.database)
    await db.connect()
    now = time.time()
    clock = [now]
    bus = InProcessEventBus()
    service = IncidentService(cfg, db, bus, clock=lambda: clock[0])
    service.start()
    early = await an_event(db, "street", "street", now - 10, state="confirmed",
                           label="car_damage", level="critical")  # fmt: skip
    await service.for_alert(early)
    assert service.active(now) is not None
    clock[0] = now + 20
    await db.update_event("street", state="dismissed")
    await bus.publish("event.dismissed", {"id": "street"})
    for _ in range(50):
        await asyncio.sleep(0.01)
        if service.active(clock[0]) is None:
            break
    mode = read_incident(service.mode_path)
    assert mode is not None and mode.until == now + 20, "ended when it was taken back"
    assert service.active(now + 21) is None

    # two alerts in one incident: taking one back keeps the other's
    clock[0] = now + 100
    first = await an_event(db, "yard", "yard", now + 90, state="confirmed",
                           label="person_at_house", level="elevated")  # fmt: skip
    await service.for_alert(first)
    second = await an_event(db, "door", "door", now + 110, state="confirmed",
                            label="car_damage", level="critical")  # fmt: skip
    clock[0] = now + 115
    await service.for_alert(second)
    assert not service.taken_back(second), "the incident began with another alert"
    assert service.active(now + 300) is not None
    await service.stop()
    await db.close()


async def test_an_alert_a_calibration_step_quietened_starts_no_incident_mode(
    tmp_path: Path,
) -> None:
    cfg = config(tmp_path, look=False)
    db = Database(cfg.storage.database)
    await db.connect()
    alert = await an_event(db, "street", "street", time.time(), state="confirmed",
                           label="person_at_house", level="elevated")  # fmt: skip
    intent = dict(alert.intent or {}, calibration={"step": 1})
    await db.update_event("street", intent=intent)
    service = IncidentService(cfg, db, InProcessEventBus())
    await service.for_alert(await db.get_event("street"))  # type: ignore[arg-type]
    assert read_incident(service.mode_path) is None
    await db.close()


class FakeModel:
    """The judge's model for second opinions: answers `answer`, after `delay` seconds."""

    def __init__(self, answer: str | Exception, delay: float = 0.0) -> None:
        self.answer, self.delay = answer, delay
        self.endpoint = type("Endpoint", (), {"max_image_side": 1024})()
        self.calls: list[dict[str, Any]] = []

    async def ask(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        await asyncio.sleep(self.delay)
        if isinstance(self.answer, Exception):
            raise self.answer
        return type("Answer", (), {"data": {"same_person": self.answer}})()


@pytest.mark.parametrize(
    ("model", "evidence", "check"),
    [
        (FakeModel("yes"), "look", "yes"),
        (FakeModel("no"), "time", "no"),
        (FakeModel("yes", delay=5.0), "time", "late"),
        (FakeModel(RuntimeError("the model server is down")), "time", "failed"),
        (None, "time", "no_model"),
    ],
)
async def test_the_service_asks_the_model_and_never_waits_past_its_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: FakeModel | None, evidence: str,
    check: str,
) -> None:
    cfg = config(tmp_path, look=True, look_confirm_timeout="1s")
    db = Database(cfg.storage.database)
    await db.connect()
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"not decoded here")
    now = time.time()
    alert = await an_event(db, "alert", "street", now - 30, state="confirmed",
                           label="door_or_gate_attempt", level="critical", clip=str(clip),
                           boxes=[sure()])  # fmt: skip
    await an_event(db, "other", "yard", now - 90, state="observed", judged=False,
                   clip=str(clip), boxes=[sure()])  # fmt: skip

    async def crop(*_a: Any, **_k: Any) -> bytes:
        return b"jpeg"

    async def look(*_a: Any, **_k: Any) -> Look:
        return LOOKS["dark"]

    monkeypatch.setattr("vidette.incident.service.person_crop", crop)
    monkeypatch.setattr("vidette.incident.service.look_of", look)

    async def the_model() -> Any:
        return model

    service = IncidentService(cfg, db, InProcessEventBus(), clock=lambda: now, model=the_model)
    started = time.monotonic()
    record = await service.for_alert(alert)
    assert time.monotonic() - started < 4, "a slow model holds nothing up"
    assert record is not None
    assert [(link.evidence, link.check) for link in record.links] == [(evidence, check)]
    stored = await db.get_event("alert")
    assert stored is not None and stored.intent is not None
    assert stored.intent["incident"]["links"][0]["evidence"] == evidence, "stored either way"
    if model is not None:
        assert len(model.calls) == 1 and len(model.calls[0]["images"]) == 2
        assert model.calls[0]["schema_name"] == "same_person"
    await db.close()


# --- the bot and the assistant ------------------------------------------------------------------


async def test_the_alert_says_where_else_the_same_person_was_and_sends_that_clip(
    tmp_path: Path,
) -> None:
    from test_telegram import alert, bot, event

    b = await bot(tmp_path)
    linked_id = await event(b, "20260115-101400", state="dismissed", scenario="passer_by",
                            level="none")  # fmt: skip
    event_id = await event(b, "20260115-101500")
    row = await b.db.get_event(event_id)
    linked_row = await b.db.get_event(linked_id)
    assert row is not None and linked_row is not None
    record = {"event_id": linked_id, "camera": "front_door", "at": linked_row.started_at,
              "gap_s": -60.0, "evidence": "look", "score": 0.91, "state": "dismissed",
              "label": "passer_by", "level": "none", "rationale": "Человек у стены дома.",
              "approximate": True}  # fmt: skip
    nearby = dict(record, event_id="other", evidence="time", gap_s=-100.0,
                  rationale="Кто-то проходит мимо.")  # fmt: skip
    intent = dict(row.intent or {},
                  incident={"id": "inc", "role": "alert", "links": [record, nearby]})  # fmt: skip
    await b.db.update_event(event_id, intent=intent)
    await alert(b, event_id)
    text = b.fake.all("sendMessage")[0].params["text"]
    assert "Похоже, тот же человек (одежда, сверено моделью)" in text and "около" in text
    assert "Кто-то проходит мимо" not in text, "only the same person when there is one"
    assert "Человек у стены дома" in text and "судья это пропустил" in text
    captions = [c.params.get("caption") or "" for c in b.fake.calls if c.method == "sendPhoto"]
    assert any("Похоже, тот же человек" in c for c in captions), "its best frame follows"
    await b.db.close()


def test_the_second_opinion_reads_the_answer_leniently_and_crops_inside_the_frame() -> None:
    assert opinion_of({"same_person": "Yes"}) == "yes" and opinion_of({"same_person": "no"}) == "no"
    assert opinion_of({"same_person": "maybe"}) == "unsure" and opinion_of({}) == "unsure"
    asked = question(("yard", "door"), -260.0)
    assert asked.endswith("about 4 min earlier. Is it the same person?")
    assert "within a minute" in question(("yard", "door"), 30.0)
    x, y, w, h = crop_box((0.9, 0.05, 0.1, 0.5))
    assert x >= 0 and y >= 0 and x + w <= 1.0 + 1e-9 and y + h <= 1.0 + 1e-9
    assert "gender" in SYSTEM_PROMPT and "answer no" in SYSTEM_PROMPT


def test_clothes_are_read_only_from_a_box_big_enough() -> None:
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from vidette.incident.look import _crop_histograms

    image = np.full((720, 1280, 3), 120, dtype=np.uint8)
    assert _crop_histograms(image, (0.4, 0.3, 0.05, 0.12), 96) is None, "86 px: too small"
    assert _crop_histograms(image, (0.4, 0.3, 0.05, 0.12), 48) is not None
    assert _crop_histograms(image, (0.4, 0.3, 0.08, 0.3), 96) is not None


def test_the_incident_section_parses_and_defaults() -> None:
    cfg = VidetteConfig.model_validate({})
    assert cfg.incident.enabled and cfg.incident.seconds("keep_for") == 600
    assert cfg.understanding.windows.seconds("long_clip") == 30
    assert json.loads(json.dumps(cfg.incident.model_dump(mode="json")))["link_within"] == "3m"
    assert cfg.incident.look_min_person == 0.65 and cfg.incident.look_min_box_px == 96
    assert cfg.incident.seconds("look_confirm_timeout") == 90
    with pytest.raises(ValueError, match="look_confirm_timeout"):
        VidetteConfig.model_validate({"incident": {"look_confirm_timeout": "0s"}})
