"""The verdict worker and the backend switch: closed incidents become confirmed or
dismissed events, only with a selected backend, only once, never from stale incidents."""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fakes.openai_api import FakeVlmApi
from fastapi.testclient import TestClient
from test_clipfolder import collected_clip

from vidette.api.app import create_app
from vidette.core.config import VidetteConfig, VlmBackend
from vidette.core.events import InProcessEventBus
from vidette.core.incidents import Incident
from vidette.db import Database
from vidette.events.intake import EventIntake
from vidette.runtime import AppRuntime
from vidette.verdicts.base import Case, PolicyText, Verdict
from vidette.verdicts.worker import VerdictWorker


@dataclass
class ScriptedJudge:
    verdict: Verdict
    seen: list[tuple[Case, PolicyText]] = field(default_factory=list)
    name: str = "vlm-local"
    description: str = "scripted"

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        self.seen.append((case, policy))
        return self.verdict


async def _emit(kind: str, payload: dict[str, Any]) -> None:
    return None


def config(tmp_path: Path, **extra: Any) -> VidetteConfig:
    data: dict[str, Any] = {
        "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
        "policies": [
            {"name": "entry", "description": "someone tries the door", "cameras": ["porch"]},
        ],
    }
    data.update(extra)
    return VidetteConfig.model_validate(data)


async def setup(
    tmp_path: Path, verdict: Verdict, *, backend: VlmBackend = VlmBackend.local, **extra: Any
) -> tuple[VerdictWorker, ScriptedJudge, Database, InProcessEventBus, EventIntake]:
    cfg = config(tmp_path, **extra)
    db = Database(cfg.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    intake = EventIntake(db, bus, media_dir=cfg.storage.media_dir)
    judge = ScriptedJudge(verdict)

    async def resolver() -> VlmBackend:
        return backend

    worker = VerdictWorker(
        cfg, bus, db, emit=_emit, backend=resolver, judges=lambda _b: judge,
        media_dir=cfg.storage.media_dir,
    )  # fmt: skip
    return worker, judge, db, bus, intake


def incident(camera: str = "porch", ended_ago: float = 5.0) -> Incident:
    now = time.time()
    return Incident(
        source="clip-folder", source_id=f"clips/{camera}-{now}.mp4", camera=camera,
        started_at=now - ended_ago - 20, ended_at=now - ended_ago,
    )  # fmt: skip


async def observed(intake: EventIntake, item: Incident) -> None:
    await intake.handle("incident.closed", item.model_dump(mode="json"))


ALERT = Verdict(alert=True, confidence=0.9, rationale="A person pulls the handle.",
                label="door_handle")  # fmt: skip
SILENT = Verdict(alert=False, confidence=0.8, rationale="A courier leaves a parcel.")
UNSURE = Verdict(alert=False, abstained=True, rationale="timeout: no answer within 45 s")


async def test_alert_confirms_and_publishes(tmp_path: Path) -> None:
    worker, judge, db, bus, intake = await setup(tmp_path, ALERT)
    confirmed = bus.subscribe("event.confirmed")
    item = incident()
    await observed(intake, item)
    row = await worker.handle(item)
    assert row is not None and row.state == "confirmed" and row.policy == "entry"
    assert row.summary == "A person pulls the handle."
    assert row.intent is not None and row.intent["verdicts"][0]["label"] == "door_handle"
    topic, payload = await asyncio.wait_for(confirmed.get(), 1)
    assert topic == "event.confirmed" and payload["id"] == row.id
    assert await worker.handle(item) is None  # judged once: no longer observed
    assert len(judge.seen) == 1
    await db.close()


@pytest.mark.parametrize(
    ("verdict", "state", "summary"),
    [
        (SILENT, "dismissed", "A courier leaves a parcel."),
        (UNSURE, "observed", "no verdict: timeout: no answer within 45 s"),
    ],
)
async def test_silent_dismisses_and_no_verdict_stays_observed(
    tmp_path: Path, verdict: Verdict, state: str, summary: str
) -> None:
    worker, _judge, db, bus, intake = await setup(tmp_path, verdict)
    confirmed = bus.subscribe("event.confirmed")
    item = incident()
    await observed(intake, item)
    row = await worker.handle(item)
    assert row is not None and row.state == state and row.summary == summary
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(confirmed.get(), 0.1)  # nothing notifies
    await db.close()


async def test_sensitivity_sets_how_sure_an_alert_must_be(tmp_path: Path) -> None:
    unsure_alert = Verdict(alert=True, confidence=0.6, rationale="Maybe at the door.")
    policies = [{"name": "entry", "description": "x", "cameras": ["porch"],
                 "sensitivity": "relaxed"}]  # fmt: skip
    worker, _j, db, _bus, intake = await setup(tmp_path, unsure_alert, policies=policies)
    item = incident()
    await observed(intake, item)
    row = await worker.handle(item)
    assert row is not None and row.state == "dismissed"  # 0.6 < relaxed 0.75
    assert row.intent is not None and row.intent["verdicts"][0]["model_said_alert"] is True
    await db.close()


@pytest.mark.parametrize(
    ("backend", "item"),
    [
        (VlmBackend.none, incident()),  # off: incidents stay observed
        (VlmBackend.local, incident(camera="garden")),  # no policy for this camera
        (VlmBackend.local, incident(ended_ago=3600)),  # stale: never a burst of old alerts
    ],
)
async def test_nothing_is_judged_when_it_should_not_be(
    tmp_path: Path, backend: VlmBackend, item: Incident
) -> None:
    worker, judge, db, _bus, intake = await setup(tmp_path, ALERT, backend=backend)
    await observed(intake, item)
    assert await worker.handle(item) is None
    assert judge.seen == []
    row = await db.get_event_by_source(item.source, item.source_id)
    assert row is not None and row.state == "observed"
    await db.close()


# --- end to end: clip folder → event → VLM over HTTP → confirmed, and the switch ------


@pytest.fixture
def fake_vlm() -> Iterator[tuple[FakeVlmApi, str]]:
    api = FakeVlmApi(
        answer=lambda text, images, body: {
            "decision": "alert", "label": "door_handle", "confidence": 0.93,
            "description": "A person pulls the front door handle.",
        }
    )  # fmt: skip
    with api.serve() as url:
        yield api, url


def test_the_switch_turns_judging_on_and_a_clip_becomes_a_confirmed_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_vlm: tuple[FakeVlmApi, str]
) -> None:
    api, url = fake_vlm
    monkeypatch.setenv("VIDETTE_WEB_DIST", str(tmp_path / "no-web-dist"))
    dataset = tmp_path / "front-door"
    dataset.mkdir()
    cfg = VidetteConfig.model_validate(
        {
            "server": {"auth": {"mode": "none"}},
            "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
            "clip_folders": [{"path": str(dataset), "poll_every": "1s", "settle": "0s"}],
            "understanding": {"vlm": {"backend": "none", "local": {"base_url": url,
                                                                   "model": "fake-vlm"}}},
            "policies": [{"name": "entry-interest", "description": "door attempts"}],
        }
    )  # fmt: skip
    runtime = AppRuntime(cfg)
    confirmed = runtime.bus.subscribe("event.confirmed")
    with TestClient(create_app(runtime, workers=True)) as client:
        settings = client.get("/api/v1/settings/vlm").json()
        assert settings["backend"] == "none" and settings["source"] == "config"
        options = {o["id"]: o for o in settings["options"]}
        assert options["local"]["privacy"].startswith("Frames stay on this machine")
        assert options["cloud"]["available"] is False and "cloud" in options["cloud"]["reason"]
        assert client.put("/api/v1/settings/vlm", json={"backend": "cloud"}).status_code == 409

        switched = client.put("/api/v1/settings/vlm", json={"backend": "local"}).json()
        assert switched["backend"] == "local" and switched["source"] == "ui"
        kinds = [e["kind"] for e in client.get("/api/v1/system/events").json()]
        assert "vlm.backend_changed" in kinds

        client.portal.call(asyncio.sleep, 0.3)  # the first scan sets the folder watermark
        # The worker judges only incidents that ended in the last 15 minutes: a recent clip.
        now = datetime.now().astimezone().replace(microsecond=0)
        collected_clip(dataset, f"{now:%Y%m%d-%H%M%S}", camera="porch",
                       started=now - timedelta(seconds=10))  # fmt: skip
        for _ in range(100):
            events = client.get("/api/v1/events").json()
            if events and events[0]["state"] == "confirmed":
                break
            client.portal.call(asyncio.sleep, 0.05)
        event = events[0]
        assert event["state"] == "confirmed" and event["policy"] == "entry-interest"
        assert event["summary"] == "A person pulls the front door handle."
        topic, _payload = client.portal.call(asyncio.wait_for, confirmed.get(), 2)
        assert topic == "event.confirmed"
        usage = client.get("/api/v1/settings/vlm").json()
        local = next(o for o in usage["options"] if o["id"] == "local")
        assert local["usage_today"]["calls"] == 1 and usage["worker"]["confirmed"] == 1
    body = api.requests[0]["body"]
    assert len([p for p in body["messages"][1]["content"] if p["type"] == "image_url"]) == 4


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
async def test_frames_are_chosen_once_from_the_clip_and_kept_with_its_health(
    tmp_path: Path,
) -> None:
    clip = tmp_path / "clip.mp4"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
        "-i", "testsrc2=size=320x180:rate=15", "-t", "6", "-g", "15", "-pix_fmt", "yuv420p",
        str(clip),
    )  # fmt: skip
    assert await proc.wait() == 0
    worker, judge, db, _bus, intake = await setup(
        tmp_path,
        ALERT,
        policies=[
            {"name": "entry", "description": "door", "cameras": ["porch"]},
            {"name": "yard", "description": "yard", "cameras": ["porch"]},
        ],
    )
    item = incident().model_copy(update={"media": [str(clip)]})
    await observed(intake, item)
    row = await worker.handle(item)
    assert row is not None and row.intent is not None
    cases = [case for case, _policy in judge.seen]
    assert len(cases) == 2 and cases[0].frames is cases[1].frames  # chosen once
    chosen = cases[0].frames
    assert chosen is not None and len(chosen.paths) == 4 and chosen.method == "activity"
    listed = row.intent["frames"]
    assert [f["path"] for f in listed] == [str(p) for p in chosen.paths]
    assert all(Path(f["path"]).is_file() and f["t"] is not None for f in listed)
    assert str(tmp_path / "media" / "judge-frames" / row.id) in listed[0]["path"]
    stream = row.intent["stream"]
    assert stream["frames"] == 90 and stream["interrupted"] is False
    await db.close()


async def verdict_topic(subscription: Any) -> str:
    """The next event topic other than the intake's event.observed."""
    while True:
        topic, _payload = await asyncio.wait_for(subscription.get(), 1)
        if topic != "event.observed":
            return str(topic)


async def test_an_early_alert_comes_first_and_the_whole_clip_corrects_it(tmp_path: Path) -> None:
    worker, judge, db, bus, intake = await setup(tmp_path, ALERT)
    events = bus.subscribe("event.*")
    whole = incident().model_copy(update={"timeline": {"requested": 1.0, "closed": 2.0}})
    early = whole.model_copy(
        update={"partial": True, "timeline": {"requested": 1.0, "early": 1.5, "picked_up": 1.6}}
    )
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    row = await worker.handle(early)
    assert row is not None and row.state == "confirmed" and row.intent is not None
    assert row.intent["phase"] == "early"
    assert await verdict_topic(events) == "event.confirmed"  # the alert goes out now
    assert await worker.handle(early) is None, "one early verdict per event"

    judge.verdict = SILENT  # the whole clip: a courier, not an alert
    await observed(intake, whole)
    row = await worker.handle(whole)
    assert row is not None and row.state == "dismissed" and row.intent is not None
    assert row.intent["phase"] == "final" and row.intent["early"]["verdicts"][0]["alert"]
    assert await verdict_topic(events) == "event.dismissed"  # the bot edits its alert
    timeline = row.intent["timeline"]
    assert {"requested", "early", "early_picked_up", "early_judge_started", "closed",
            "judge_started", "judge_finished"} <= set(timeline)  # fmt: skip
    assert await worker.handle(whole) is None, "judged whole once"
    await db.close()


async def test_an_early_window_with_nobody_in_it_waits_for_the_whole_clip(tmp_path: Path) -> None:
    """ADR-0038: a car seeming to touch another in the first seconds, nobody in view."""
    nobody = ALERT.model_copy(update={"persons": 0, "rationale": "A car seems to touch one."})
    worker, judge, db, bus, intake = await setup(tmp_path, nobody)
    events = bus.subscribe("event.*")
    whole = incident()
    early = whole.model_copy(update={"partial": True})
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    row = await worker.handle(early)
    assert row is not None and row.state == "observed", "no early wake-up with nobody counted"
    assert row.intent is not None and row.intent["phase"] == "early"
    assert row.intent["verdicts"][0]["alert"], "the judge's alert is kept, it only waits"
    judge.verdict = nobody  # the whole clip still says so: the alert goes out then
    await observed(intake, whole)
    row = await worker.handle(whole)
    assert row is not None and row.state == "confirmed"
    assert await verdict_topic(events) == "event.confirmed"

    ours = nobody.model_copy(update={"household_vehicle": "hatchback"})
    worker, judge, db3, bus, intake = await setup(tmp_path / "ours", ours)
    early = incident().model_copy(update={"partial": True})
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    row = await worker.handle(early)
    assert row is not None and row.state == "confirmed", "our car brushed: at once (ADR-0041)"
    await db3.close()

    someone = ALERT.model_copy(update={"persons": 1})
    worker, judge, db2, bus, intake = await setup(tmp_path / "someone", someone)
    early = incident().model_copy(update={"partial": True})
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    row = await worker.handle(early)
    assert row is not None and row.state == "confirmed", "someone counted: wakes now, as before"
    await db.close()
    await db2.close()


async def test_an_early_nothing_never_hides_a_later_alert(tmp_path: Path) -> None:
    worker, judge, db, bus, intake = await setup(tmp_path, SILENT)
    confirmed = bus.subscribe("event.confirmed")
    whole = incident()
    early = whole.model_copy(update={"partial": True})
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    row = await worker.handle(early)
    assert row is not None and row.state == "observed" and row.intent is not None
    assert row.intent["phase"] == "early"
    judge.verdict = ALERT
    await observed(intake, whole)
    row = await worker.handle(whole)
    assert row is not None and row.state == "confirmed"
    topic, _ = await asyncio.wait_for(confirmed.get(), 1)
    assert topic == "event.confirmed"
    await db.close()


async def test_an_early_alert_stands_when_the_clip_gets_no_verdict(tmp_path: Path) -> None:
    worker, judge, db, bus, intake = await setup(tmp_path, ALERT)
    updated = bus.subscribe("event.updated")
    whole = incident()
    early = whole.model_copy(update={"partial": True})
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    await worker.handle(early)
    judge.verdict = UNSURE
    await observed(intake, whole)
    row = await worker.handle(whole)
    assert row is not None and row.state == "confirmed" and row.intent is not None
    assert row.intent["verdicts"][0]["alert"] and row.intent["final"]["verdicts"][0]["abstained"]
    topic, _ = await asyncio.wait_for(updated.get(), 1)
    assert topic == "event.updated"
    await db.close()


async def test_the_whole_clip_waiting_is_never_replaced_by_its_early_window(
    tmp_path: Path,
) -> None:
    worker, _judge, db, _bus, _intake = await setup(tmp_path, ALERT)
    pending: dict[str, Incident] = {}
    whole = incident()
    worker._take(pending, ("incident.closed", whole.model_dump(mode="json")))
    early = whole.model_copy(update={"partial": True})
    worker._take(pending, ("incident.updated", early.model_dump(mode="json")))
    assert not pending[whole.key].partial
    worker._take(pending, ("incident.updated", incident().model_dump(mode="json")))
    assert len(pending) == 1, "an update that is not an early window is not judged"
    await db.close()


def test_the_early_moment_at_our_car_is_judged_again_with_the_whole_clip(tmp_path: Path) -> None:
    """ADR-0041: a vehicle that brushed the household's car in the first seconds may be
    gone from the rest of the clip; its frames are judged again, first."""
    from vidette.verdicts.base import FrameSet
    from vidette.verdicts.worker import early_moment, with_early_moment

    frames = []
    for n in (1, 2):
        path = tmp_path / f"{n}.jpg"
        path.write_bytes(b"\xff\xd8\xff\xd9")
        frames.append({"path": str(path), "t": float(n)})
    brushed = {"alert": True, "household_vehicle": "hatchback", "persons": 0}
    intent = {"phase": "early", "verdicts": [brushed], "frames": frames}
    moment = early_moment(intent)
    assert moment is not None and moment.times == [1.0, 2.0]
    assert early_moment({**intent, "phase": "final"}) is None
    assert early_moment({**intent, "verdicts": [{**brushed, "persons": 1}]}) is None, "people"
    assert early_moment({**intent, "verdicts": [{**brushed, "household_vehicle": None}]}) is None
    assert early_moment({**intent, "frames": [{"path": str(tmp_path / "gone.jpg")}]}) is None
    chosen = FrameSet([tmp_path / "1.jpg"], [5.0], "activity")
    track, windows, sets = with_early_moment(None, moment, chosen)  # type: ignore[misc]
    assert track == [] and [w.early for w in windows] == [True, False]
    assert sets[0] is moment and sets[1] is chosen and windows[1].activity
    assert with_early_moment(None, None, chosen) is None


async def test_a_whole_clip_without_a_person_track_is_judged_with_its_early_moment(
    tmp_path: Path,
) -> None:
    from vidette.verdicts.base import FrameSet
    from vidette.verdicts.worker import with_early_moment

    worker, judge, db, _bus, _intake = await setup(tmp_path, ALERT)
    frame = tmp_path / "1.jpg"
    frame.write_bytes(b"\xff\xd8\xff\xd9")
    moment = FrameSet([frame], [1.0], "early")
    chosen = FrameSet([frame], [6.0], "activity")
    planned = with_early_moment(None, moment, chosen)
    assert planned is not None
    case = Case(incident(), frames=chosen)
    verdict, shown, record = await worker._judge_windows(
        judge, case, worker._config.policies[0], planned
    )
    assert verdict.alert and shown is moment, "the early moment's words and frames"
    assert record["plan"][0]["early"] is True and verdict.person_at_s is None
    await db.close()


async def _clip(path: Path) -> Path:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
        "-i", "testsrc2=size=320x180:rate=15", "-t", "4", "-g", "15", "-pix_fmt", "yuv420p",
        str(path),
    )  # fmt: skip
    assert await proc.wait() == 0
    return path


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
async def test_a_stronger_second_look_stops_or_words_an_alert(tmp_path: Path) -> None:
    """ADR-0042: its sure "not an alert" stops the alert; its alert lends its words."""
    clip = await _clip(tmp_path / "clip.mp4")
    second_look = {"model": "stronger", "frames": 4, "veto_at": 0.8}
    cases = [
        (Verdict(alert=False, confidence=0.9, label="passer_by",
                 rationale="A woman walks past the car."), "dismissed", "passer_by"),
        (Verdict(alert=False, confidence=0.6, label="passer_by",
                 rationale="Maybe walks past."), "confirmed", "door_handle"),
        (Verdict(alert=True, confidence=0.7, label="door_handle",
                 rationale="A man pulls the car door handle twice."), "confirmed", "door_handle"),
        (Verdict(alert=False, abstained=True, rationale="unsure"), "confirmed", "door_handle"),
    ]  # fmt: skip
    for n, (looked, state, label) in enumerate(cases):
        folder = tmp_path / f"c{n}"
        worker, _judge, db, _bus, intake = await setup(
            folder, ALERT, understanding={"judge": {"second_look": second_look},
                                          "vlm": {"cloud": {"preset": "anthropic",
                                                            "api_key": "test-key"}}},
        )  # fmt: skip
        worker._second_look = ScriptedJudge(looked)
        item = incident().model_copy(update={"media": [str(clip)]})
        await observed(intake, item)
        row = await worker.handle(item)
        assert row is not None and row.state == state, n
        record = (row.intent or {})["verdicts"][0]
        assert record["label"] == label and record["second_look"]["model"] is None
        if n == 0:
            assert record["second_look"]["vetoed"] == "door_handle"
            assert record["rationale"] == "A woman walks past the car."
        if n == 2:
            assert record["rationale"] == "A man pulls the car door handle twice."
        if n in (1, 3):
            assert record["rationale"] == "A person pulls the handle."
        assert len(worker._second_look.seen) == 1  # type: ignore[attr-defined]
        assert len(worker._second_look.seen[0][0].frames.paths) == 4  # type: ignore[attr-defined,union-attr]
        await db.close()

    early_folder = tmp_path / "early"
    worker, _judge, db, _bus, intake = await setup(
        early_folder, ALERT, understanding={"judge": {"second_look": second_look},
                                            "vlm": {"cloud": {"preset": "anthropic",
                                                              "api_key": "test-key"}}},
    )  # fmt: skip
    worker._second_look = ScriptedJudge(cases[0][0])
    early = incident().model_copy(update={"partial": True, "media": [str(clip)]})
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    row = await worker.handle(early)
    assert row is not None and row.state == "confirmed", "an early window is not looked at"
    assert worker._second_look.seen == []  # type: ignore[attr-defined]
    await db.close()


# --- an early alert about a car waits for the whole clip (ADR-0045) -----------------------

CAR_LEVELS = {
    "critical": {"wake": "always", "scenarios": {
        "car_tampering": "tries a car's doors", "door_or_gate_attempt": "tries the door"}},
    "none": {"wake": "never", "scenarios": {"passer_by": "walks past"}},
}  # fmt: skip
AT_THE_CAR = Verdict(alert=True, confidence=0.6, label="car_tampering", level="critical",
                     persons=1, rationale="A man leans to the white car.")  # fmt: skip
WALKS_PAST = Verdict(alert=False, confidence=0.8, label="passer_by", level="none", persons=1,
                     rationale="A man walks past the white car.")  # fmt: skip


async def car_setup(
    tmp_path: Path, verdict: Verdict, **worker: Any
) -> tuple[VerdictWorker, ScriptedJudge, Database, InProcessEventBus, EventIntake]:
    policies = [{"name": "home", "description": "A house.", "cameras": ["porch"],
                 "levels": CAR_LEVELS, "early_waits": ["car_tampering"]}]  # fmt: skip
    cfg = config(tmp_path, policies=policies)
    db = Database(cfg.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    intake = EventIntake(db, bus, media_dir=cfg.storage.media_dir)
    judge = ScriptedJudge(verdict)

    async def resolver() -> VlmBackend:
        return VlmBackend.local

    made = VerdictWorker(
        cfg, bus, db, emit=_emit, backend=resolver, judges=lambda _b: judge,
        media_dir=cfg.storage.media_dir, **worker,
    )  # fmt: skip
    return made, judge, db, bus, intake


async def early_then_whole(
    worker: VerdictWorker, intake: EventIntake
) -> tuple[Incident, Any]:
    whole = incident()
    early = whole.model_copy(update={"partial": True})
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    row = await worker.handle(early)
    return whole, row


async def no_topic(subscription: Any, wait: float = 0.1) -> None:
    """Nothing but the intake's event.observed was published."""
    with contextlib.suppress(TimeoutError):
        while True:
            topic, _payload = await asyncio.wait_for(subscription.get(), wait)
            assert topic == "event.observed", f"{topic} published"


async def test_an_early_alert_at_a_car_waits_and_the_whole_clip_drops_it(tmp_path: Path) -> None:
    worker, judge, db, bus, intake = await car_setup(tmp_path, AT_THE_CAR)
    events = bus.subscribe("event.*")
    whole, row = await early_then_whole(worker, intake)
    assert row is not None and row.state == "observed", "no wake-up from the first seconds"
    assert row.intent is not None and row.intent["phase"] == "early"
    assert row.intent["held"]["scenario"] == "car_tampering" and row.intent["verdicts"][0]["alert"]
    assert worker.status.held == 1
    await no_topic(events)
    assert await worker._sent_early(whole), "its whole clip comes first, like an alert's"

    judge.verdict = WALKS_PAST  # the whole clip: he walks on
    await observed(intake, whole)
    row = await worker.handle(whole)
    assert row is not None and row.state == "dismissed" and row.intent is not None
    assert row.intent["early"]["held"]["outcome"] == "dismissed" and "held" not in row.intent
    assert await verdict_topic(events) == "event.dismissed"  # nobody was woken for it
    assert worker.status.held_dropped == 1 and worker.status.confirmed == 0
    await worker.stop()
    await db.close()


async def test_a_held_early_alert_goes_out_with_the_whole_clips_alert(tmp_path: Path) -> None:
    worker, judge, db, bus, intake = await car_setup(tmp_path, AT_THE_CAR)
    events = bus.subscribe("event.*")
    whole, _row = await early_then_whole(worker, intake)
    judge.verdict = AT_THE_CAR.model_copy(update={"rationale": "He pulls the door handle."})
    await observed(intake, whole)
    row = await worker.handle(whole)
    assert row is not None and row.state == "confirmed" and row.intent is not None
    assert row.intent["phase"] == "final" and row.summary == "He pulls the door handle."
    assert row.intent["early"]["held"]["outcome"] == "alert"
    assert await verdict_topic(events) == "event.confirmed", "a new alert, not an edit"
    await worker.stop()
    await db.close()


async def test_a_held_early_alert_goes_out_when_the_clip_gets_no_verdict(tmp_path: Path) -> None:
    worker, judge, db, bus, intake = await car_setup(tmp_path, AT_THE_CAR)
    events = bus.subscribe("event.*")
    whole, _row = await early_then_whole(worker, intake)
    judge.verdict = UNSURE
    await observed(intake, whole)
    row = await worker.handle(whole)
    assert row is not None and row.state == "confirmed" and row.intent is not None
    assert row.summary == "A man leans to the white car.", "what the first seconds saw"
    assert row.intent["final"]["held"]["outcome"] == "no verdict" and row.policy == "home"
    assert row.intent["verdicts"][0]["label"] == "car_tampering" and "held" not in row.intent
    assert await verdict_topic(events) == "event.confirmed"
    await worker.stop()
    await db.close()


async def test_a_held_early_alert_is_released_like_an_alerts_clip(tmp_path: Path) -> None:
    """The judge cannot deliver the whole clip in time (or the pre-filter leaves it out):
    the early alert goes out as it is, never lost."""
    worker, _judge, db, bus, intake = await car_setup(tmp_path, AT_THE_CAR)
    events = bus.subscribe("event.*")
    whole, _row = await early_then_whole(worker, intake)
    await observed(intake, whole)
    worker._watch_alert_clip(whole)
    await worker._release(whole, "no verdict within 120 s (still waiting)")
    row = await db.get_event_by_source(whole.source, whole.source_id)
    assert row is not None and row.state == "confirmed" and row.intent is not None
    assert row.intent["final"]["why"].startswith("no verdict within")
    assert row.intent["held"]["outcome"] == "released" and worker.status.released == 1
    assert await verdict_topic(events) == "event.confirmed"
    await worker.stop()
    await db.close()


async def test_a_held_early_alert_goes_out_while_the_recording_goes_on(tmp_path: Path) -> None:
    worker, judge, db, bus, intake = await car_setup(tmp_path, AT_THE_CAR, early_hold_s=0.05)
    events = bus.subscribe("event.*")
    whole, _row = await early_then_whole(worker, intake)
    assert await verdict_topic(events) == "event.confirmed", "sent once the hold is over"
    row = await db.get_event_by_source(whole.source, whole.source_id)
    assert row is not None and row.state == "confirmed" and row.intent is not None
    assert row.intent["phase"] == "early" and row.intent["held"]["outcome"] == "sent early"
    assert row.summary == "A man leans to the white car."
    assert await worker._sent_early(whole), "its whole clip completes it, as before"
    judge.verdict = WALKS_PAST
    await observed(intake, whole)
    row = await worker.handle(whole)
    assert row is not None and row.state == "dismissed", "corrected like any early alert"
    await worker.stop()
    await db.close()


async def test_a_held_early_alert_waits_no_longer_once_its_clip_is_in(tmp_path: Path) -> None:
    worker, _judge, db, bus, intake = await car_setup(tmp_path, AT_THE_CAR, early_hold_s=0.05)
    events = bus.subscribe("event.*")
    whole, _row = await early_then_whole(worker, intake)
    worker._watch_alert_clip(whole)  # the clip arrived: the recording is over
    await asyncio.sleep(0.15)
    await no_topic(events)
    row = await db.get_event_by_source(whole.source, whole.source_id)
    assert row is not None and row.state == "observed"
    await worker.stop()
    await db.close()


async def test_other_early_alerts_still_wake_at_once(tmp_path: Path) -> None:
    door = AT_THE_CAR.model_copy(update={"label": "door_or_gate_attempt"})
    worker, _judge, db, bus, intake = await car_setup(tmp_path, door)
    events = bus.subscribe("event.*")
    _whole, row = await early_then_whole(worker, intake)
    assert row is not None and row.state == "confirmed" and "held" not in (row.intent or {})
    assert await verdict_topic(events) == "event.confirmed"
    await worker.stop()
    await db.close()


async def test_early_alerts_left_waiting_by_a_restart_go_out(tmp_path: Path) -> None:
    worker, _judge, db, bus, intake = await car_setup(tmp_path, AT_THE_CAR)
    events = bus.subscribe("event.*")
    whole, _row = await early_then_whole(worker, intake)
    await worker._held_since_restart()
    row = await db.get_event_by_source(whole.source, whole.source_id)
    assert row is not None and row.state == "confirmed" and row.intent is not None
    assert row.intent["held"]["why"] == "the service restarted while it waited"
    assert await verdict_topic(events) == "event.confirmed"
    await worker.stop()
    await db.close()


def test_early_waits_names_scenarios_of_the_policy(tmp_path: Path) -> None:
    policy = {"name": "home", "description": "A house.", "levels": CAR_LEVELS}
    assert config(tmp_path, policies=[{**policy, "early_waits": ["car_tampering"]}])
    with pytest.raises(ValueError, match="early_waits 'car_damage' is not a scenario"):
        config(tmp_path, policies=[{**policy, "early_waits": ["car_damage"]}])
