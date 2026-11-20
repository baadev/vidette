"""Test mode (vidette.testmode, `/test` in the bot): for 15 or 60 minutes the household
counts as strangers, so a staged test wakes someone the way a stranger would, and its
alerts stay out of the numbers and out of what the judges learn. A fake Bot API and a
scripted judge stand in for Telegram and the model; nothing here touches the network."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from test_cloud_identities import door_case, door_try, household, report, shared_config
from test_cloud_judge import KEY, LEVEL_POLICY, StubAnthropic, claude_client, claude_endpoint
from test_cloud_judge import images as sent_images
from test_cloud_judge import texts as sent_texts
from test_telegram import (
    ALERTS,
    OWNER,
    STRANGER_CHAT,
    Bot,
    alert,
    bot,
    callback,
    command,
    event,
    known_people,
)

from vidette import testmode
from vidette.calibration.rules import marks_from
from vidette.core.config import VidetteConfig, VlmBackend, Wake
from vidette.core.events import InProcessEventBus
from vidette.core.incidents import Incident
from vidette.db import Database
from vidette.eval.alerts import build_set
from vidette.events.intake import EventIntake
from vidette.people.report import PeopleReport, SeenPerson
from vidette.preferences import metrics
from vidette.preferences.memory import examples_from
from vidette.preferences.ratings import of_event
from vidette.preferences.suggest import find
from vidette.telegram.routing import decide, known_only
from vidette.telegram.text import clock
from vidette.testmode import TestMode, Window, household_unknown, minutes_from
from vidette.verdicts.base import Case, PolicyText, Verdict
from vidette.verdicts.vehicles import household_only
from vidette.verdicts.vlm import vlm_judge
from vidette.verdicts.worker import VerdictWorker

AT = datetime(2026, 11, 21, 14, 0).timestamp()


@dataclass
class Meta:
    """The database's meta table, in memory."""

    values: dict[str, str] = field(default_factory=dict)

    async def get_meta(self, key: str) -> str | None:
        return self.values.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.values[key] = value


def press(data: str, message_id: int, *, chat: int = OWNER, n: int = 1) -> dict[str, Any]:
    return {
        "update_id": n,
        "callback_query": {
            "id": f"cb{n}", "from": {"id": chat}, "data": data,
            "message": {"message_id": message_id, "chat": {"id": chat},
                        "message_thread_id": ALERTS},
        },
    }  # fmt: skip


def buttons(params: dict[str, Any]) -> list[tuple[str, str]]:
    markup = params.get("reply_markup") or {}
    return [(b["text"], b["callback_data"]) for row in markup["inline_keyboard"] for b in row]


def in_test(b: Bot, minutes: int = 15) -> dict[str, Any]:
    """`intent.test_mode` of an event judged during a test that started a minute ago."""
    since = b.clock[0] - 60
    return {"test_mode": {"since": since, "until": since + minutes * 60}}


# --- the switch ------------------------------------------------------------------------------


async def test_a_test_ends_by_itself_keeps_its_events_and_survives_a_restart() -> None:
    meta, clock = Meta(), [AT]
    switch = TestMode(meta, clock=lambda: clock[0])
    await switch.load()
    assert switch.window is None and switch.active() is None and await switch.stop() is None

    window = await switch.start(15, chat=OWNER, thread=ALERTS)
    assert (window.since, window.until) == (AT, AT + 900)
    assert switch.covering(AT) and switch.covering(AT + 900) and not switch.covering(AT - 1)

    clock[0] = AT + 600  # 60 minutes from now, the test's start stays
    window = await switch.start(60, chat=OWNER, thread=ALERTS)
    assert (window.since, window.until) == (AT, AT + 600 + 3600)

    restarted = TestMode(meta, clock=lambda: clock[0])  # what a restart reads
    await restarted.load()
    assert restarted.window == window and restarted.active() == window

    clock[0] = window.until + 1
    assert restarted.active() is None, "over by itself"
    assert restarted.covering(AT + 1200) == window, "its clips judged late are still its own"
    assert restarted.window is not None and not restarted.window.said_end
    await restarted.end_said()
    assert Window.parse(meta.values[testmode.KEY]) == dataclasses.replace(window, said_end=True)

    clock[0] += 3600
    await restarted.start(15, chat=OWNER, thread=None)
    clock[0] += 120
    stopped = await restarted.stop()
    assert stopped is not None and stopped.until == clock[0] and stopped.said_end
    assert restarted.active() is None and restarted.covering(clock[0] - 60) == stopped


def test_what_follows_the_command() -> None:
    assert minutes_from("") is None
    assert minutes_from(" 60 ") == 60 and minutes_from("15 мин") == 15
    assert minutes_from("60min") == 60
    assert minutes_from("стоп") == "stop" and minutes_from("STOP") == "stop"
    assert minutes_from("30") == "30", "only 15 and 60 are offered"
    assert minutes_from("завтра") == "завтра"


# --- quiet vs test: who wakes ---------------------------------------------------------------


def test_the_household_counts_as_strangers_and_an_unreadable_face_stays_unreadable() -> None:
    people = known_people("known")
    ordinary: dict[str, Any] = {"people": people}
    staged: dict[str, Any] = {"people": people, "test_mode": {"since": AT, "until": AT + 900}}
    assert known_only(testmode.alerting_people(ordinary), 1)
    assert not known_only(testmode.alerting_people(staged), 1)
    assert decide(Wake.unless_known, testmode.alerting_people(ordinary), 1, quiet=False) == (
        "digest"
    )
    assert decide(Wake.unless_known, testmode.alerting_people(staged), 1, quiet=False) == "alert"
    # the report kept on the event is what the face check found
    assert staged["people"]["seen"][0]["status"] == "known"
    # a face too small to tell was never "known": it wakes either way
    small = known_people("unclear")
    for intent in ({"people": small}, {"people": small, "test_mode": staged["test_mode"]}):
        assert decide(Wake.unless_known, testmode.alerting_people(intent), 1, quiet=False) == (
            "alert"
        )
    # a test's report that cannot be read wakes (fail toward alerting)
    broken = {"people": {"seen": [{"status": "known"}]}, "test_mode": staged["test_mode"]}
    assert testmode.alerting_people(broken) is None


def test_the_household_vehicles_rule_reads_them_as_strangers() -> None:
    ours = PeopleReport.model_validate(known_people("known"))
    assert household_only(ours, 1)
    as_strangers = household_unknown(ours)
    assert not household_only(as_strangers, 1)
    [person] = as_strangers.seen
    assert person.status == "unknown" and person.name is None and person.person is None


async def test_quiet_for_our_own_people_a_test_wakes_and_says_so(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    sam = known_people("known")
    quiet = await event(b, "a", scenario="person_at_house", level="elevated", people=sam)
    assert await alert(b, quiet) == [], "only our own people: the digest"

    b.clock[0] += 400  # past `collapse`
    staged = await event(
        b, "b", scenario="person_at_house", level="elevated", people=sam, extra=in_test(b)
    )
    [sent] = await alert(b, staged)
    assert sent.kind == "alert" and sent.chat_id == OWNER
    lines = b.fake.last("sendMessage").params["text"].split("\n")
    until = clock(b.clock[0] - 60 + 900, now=b.clock[0])
    assert lines[0] == f"🧪 Тестовый режим до {until}", "one line says it is a test"
    assert "Sam" in "\n".join(lines), "the alert still says who it was"


# --- the bot: /тест, its buttons, its end ----------------------------------------------------


async def test_the_command_its_buttons_and_the_end_said_once(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    service, now = b.service, b.clock[0]

    await service.handle_update(command("/тест", thread=ALERTS))
    reply = b.fake.last("sendMessage").params
    window = service.test_mode.active()
    assert window is not None and (window.since, window.until) == (now, now + 900)
    until = clock(now + 900, now=now)
    assert reply["text"].startswith(f"🧪 Тестовый режим до {until}: свои будят, как чужие")
    assert reply["message_thread_id"] == ALERTS
    assert buttons(reply) == [("🧪 60 мин", "tm:60"), ("⏹ Стоп", "tm:stop")]
    status = await service.status_text()
    assert f"🧪 Тестовый режим до {until}" in status

    await service.handle_update(press("tm:60", 500, chat=STRANGER_CHAT))
    assert service.test_mode.active() == window, "strangers press nothing"
    await service.handle_update(press("tm:60", 500))
    edited = b.fake.last("editMessageText").params
    assert service.test_mode.active() is not None
    assert service.test_mode.active().until == now + 3600  # type: ignore[union-attr]
    assert buttons(edited) == [("🧪 15 мин", "tm:15"), ("⏹ Стоп", "tm:stop")]
    later = clock(now + 3600, now=now)
    assert b.fake.last("answerCallbackQuery").params["text"] == f"Тест до {later}"

    await service.handle_update(command("/test@fake_vidette_bot стоп"))
    assert b.fake.last("sendMessage").params["text"] == (
        "🧪 Тестовый режим выключен, всё как обычно."
    )
    assert service.test_mode.active() is None
    sent = len(b.fake.all("sendMessage"))
    assert await service.end_test_mode() is None and len(b.fake.all("sendMessage")) == sent, (
        "stopped by hand: its reply said it, nothing more"
    )
    await service.handle_update(command("/тест стоп"))
    assert b.fake.last("sendMessage").params["text"] == "🧪 Тестовый режим и так выключен."
    await service.handle_update(command("/тест 30"))
    assert b.fake.last("sendMessage").params["text"].startswith("🧪 /тест: 15 минут")
    assert service.test_mode.active() is None

    await service.handle_update(command("/test", thread=ALERTS))
    assert await service.end_test_mode() == 900.0, "nothing to say for 15 minutes"
    b.clock[0] = now + 901
    assert await service.end_test_mode() is None
    end = b.fake.last("sendMessage").params
    assert end["text"] == "🧪 Тестовый режим закончился, всё как обычно."
    assert end["chat_id"] == OWNER and end["message_thread_id"] == ALERTS
    assert buttons(end) == [("🧪 15 мин", "tm:15")]
    sent = len(b.fake.all("sendMessage"))
    await service.end_test_mode()
    assert len(b.fake.all("sendMessage")) == sent, "said once"


async def test_after_a_restart_the_end_is_said_once_and_never_hours_late(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    now = b.clock[0]
    await b.service.handle_update(command("/тест", thread=ALERTS))
    b.clock[0] = now + 900 + 1200  # the service was down when it ended, 20 minutes ago
    restarted = TestMode(b.db, clock=lambda: b.clock[0])
    await restarted.load()
    assert restarted.window is not None and not restarted.window.said_end
    b.service.test_mode = restarted
    await b.service.end_test_mode()
    assert b.fake.last("sendMessage").params["text"].startswith("🧪 Тестовый режим закончился")

    await b.service.handle_update(command("/тест", thread=ALERTS))
    sent = len(b.fake.all("sendMessage"))
    b.clock[0] += 900 + 7200  # two hours after it ended: nobody needs to hear it now
    assert await b.service.end_test_mode() is None
    assert len(b.fake.all("sendMessage")) == sent
    assert b.service.test_mode.window is not None and b.service.test_mode.window.said_end


# --- the judge in test mode -----------------------------------------------------------------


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
class OursAtTheGate:
    """A face check that recognises one enrolled person."""

    async def check(self, case: Case, crops: Any = None, persons: Any = None) -> PeopleReport:
        return PeopleReport(
            checked_at=datetime.fromtimestamp(AT, UTC), engine="fake", threshold=0.4,
            enrolled=1, frames_checked=4, frames_with_readable_faces=2,
            seen=[SeenPerson(n=1, status="known", person="sam", name="Sam", score=0.71,
                             frames=[0, 1], face_px=90)],
        )  # fmt: skip


async def _judged(tmp_path: Path, *, test: bool) -> tuple[dict[str, Any], Case, PolicyText]:
    config = VidetteConfig.model_validate(
        {
            "storage": {"media_dir": str(tmp_path / "m"), "database": str(tmp_path / "v.db")},
            "policies": [{"name": "yard", "description": "Strangers in the yard.",
                          "known_people": "quiet"}],
        }
    )  # fmt: skip
    db = Database(config.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    intake = EventIntake(db, bus, media_dir=config.storage.media_dir)
    judge = ScriptedJudge(Verdict(alert=True, confidence=0.9, persons=1, rationale="At the gate."))
    switch = TestMode(db, clock=lambda: AT)
    if test:
        await switch.start(15, chat=OWNER, thread=None)

    async def local() -> VlmBackend:
        return VlmBackend.local

    worker = VerdictWorker(
        config, bus, db, emit=_noop, backend=local, judges=lambda _b: judge,
        media_dir=config.storage.media_dir, clock=lambda: AT + 30,
        people=OursAtTheGate(), test_mode=switch,
    )  # fmt: skip
    item = Incident(source="clip-folder", source_id="clips/yard-1.mp4", camera="yard",
                    started_at=AT, ended_at=AT + 20)  # fmt: skip
    await intake.handle("incident.closed", item.model_dump(mode="json"))
    row = await worker.handle(item)
    assert row is not None and row.intent is not None
    await db.close()
    [(case, text)] = judge.seen
    return row.intent, case, text


async def _noop(_kind: str, _payload: dict[str, Any]) -> None:
    return None


async def test_the_judge_hears_the_household_as_strangers_only_in_a_test(tmp_path: Path) -> None:
    intent, case, text = await _judged(tmp_path / "quiet", test=False)
    assert case.people is not None and [p.name for p in case.people.known] == ["Sam"]
    assert text.known_people == "quiet" and not case.household_unknown
    assert testmode.KEY not in intent

    intent, case, text = await _judged(tmp_path / "test", test=True)
    assert case.household_unknown and text.known_people == "judge", "known_people ignored"
    assert case.people is not None and not case.people.known
    assert [p.status for p in case.people.seen] == ["unknown"]
    assert intent[testmode.KEY] == {"since": AT, "until": AT + 900}, "recorded as a test"
    assert intent["people"]["seen"][0]["name"] == "Sam", "the kept report is what was found"


async def test_a_cloud_judge_sees_no_photo_of_the_household_in_a_test(tmp_path: Path) -> None:
    household(tmp_path / "people")
    config = shared_config(tmp_path / "people")
    stub = StubAnthropic(door_try)
    client = claude_client(stub, claude_endpoint(api_key=KEY, share_identities=True))
    judge = vlm_judge(config, VlmBackend.cloud, client)
    staged = dataclasses.replace(
        door_case(), household_unknown=True, people=household_unknown(report(3))
    )
    await judge.judge(staged, LEVEL_POLICY)
    told = sent_texts(stub.requests[0])
    assert "REFERENCE PHOTOS" not in told and "recognized Ada" not in told
    assert "nobody recognized" in told
    assert len(sent_images(stub.requests[0])) == 2, "the scene's two frames, nothing else"


# --- kept apart: no label, no number, nothing learned ----------------------------------------


async def test_a_rated_test_is_no_label_no_number_and_teaches_nothing(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    staged = await event(b, "20260115-101500", extra=in_test(b))
    [row] = await alert(b, staged)
    await b.service.handle_update(callback(b, row, "ok"))
    found = await b.db.get_event(staged)
    assert found is not None and found.feedback == "up"
    assert (found.intent or {})["review"]["test"] is True, "kept as a staged test's rating"
    assert not (b.root / "labels.yaml").exists(), "never a label in the clip's dataset"

    b.clock[0] += 400  # past `collapse`
    real = await event(b, "20260115-111500")
    [other] = await alert(b, real)
    await b.service.handle_update(callback(b, other, "ok", update_id=2))
    entries = yaml.safe_load((b.root / "labels.yaml").read_text())["entries"]
    assert [e["id"] for e in entries] == ["20260115-111500"]

    rows = await b.db.feedback_events(since_ts=0)
    assert {r.id for r in rows} == {staged, real}
    by_id = {r.id: r for r in rows}
    staged_row = by_id[staged]
    rating = of_event(staged_row.intent, staged_row.feedback)
    assert rating is not None and rating.test and rating.example is None
    # the web app's 👍 writes no review: the event alone says it was a test
    assert of_event({"test_mode": {"since": 0, "until": 1}}, "up").test  # type: ignore[union-attr]
    assert [r.at for r in metrics.rated_events(rows)] == [by_id[real].started_at]
    settings = b.config.understanding.preferences
    examples = examples_from(rows, settings, ["Sam"])
    assert len(examples["front_door"].useful) == 1, "only the real alert is an example"
    assert [m.event_id for m in marks_from(rows)] == [real], "no calibration mark"
    assert find(b.config, rows, now=b.clock[0]) == []
    await b.db.close()
    assert [a.event_id for a in build_set(b.config.storage.database)] == [real], (
        "not in `vidette eval alerts`"
    )
