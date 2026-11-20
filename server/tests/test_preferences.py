"""What the household finds useful (ADR-0033): ratings that keep correctness readable,
examples both judges hear, the guarantees a learned preference can never break (a
critical alert or a stranger at night always wakes; a preference only ever sends an alert
to the digest), rules proposed in the bot and applied only on a tap, and the numbers.
A fake Bot API and a fake model API stand in; nothing here touches the network."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fakes.openai_api import FakeVlmApi
from test_eval_alerts import seeded
from test_telegram import OWNER, Bot, alert, bot, callback, event, known_people

from vidette.core.config import (
    DigestRuleConfig,
    PolicyConfig,
    PreferencesConfig,
    VidetteConfig,
    VlmBackend,
    validate_config_text,
)
from vidette.core.events import InProcessEventBus
from vidette.core.incidents import Incident
from vidette.db import Database, EventRow
from vidette.eval.alerts import (
    RatedAlert,
    Replayed,
    build_set,
    read_set,
    render,
    render_side_by_side,
    render_usefulness,
    score,
    would_wake,
    write_set,
)
from vidette.events.intake import EventIntake
from vidette.preferences import metrics
from vidette.preferences.apply import ApplyError, add_rule, insert_rule, remove_rule
from vidette.preferences.guard import digest_bound, lowering, protected
from vidette.preferences.memory import PreferenceMemory, examples_from, scrub
from vidette.preferences.ratings import correctness, read
from vidette.preferences.suggest import day_hours, find
from vidette.verdicts.base import Case, PolicyText, PreferenceText, Verdict, policy_text
from vidette.verdicts.vlm import VlmJudge, preferences_block
from vidette.verdicts.worker import VerdictWorker
from vidette.vlm.budget import MemoryLedger
from vidette.vlm.client import VlmClient
from vidette.vlm.endpoint import endpoint_for

LEVELS = {
    "critical": {
        "wake": "always",
        "scenarios": {
            "door_or_gate_attempt": "pulls or tries to open a door, a handle or a gate",
            "car_tampering": "tries the doors of a parked car",
        },
    },
    "elevated": {
        "wake": "unless_known",
        "scenarios": {"person_at_house": "a person in the yard, at the gate or a door"},
    },
    "none": {"wake": "never", "scenarios": {"passer_by": "walks past"}},
}
NOON = datetime(2026, 11, 18, 12, 0).timestamp()
MIDNIGHT = datetime(2026, 11, 18, 23, 30).timestamp()


def policy(**extra: Any) -> PolicyConfig:
    return PolicyConfig.model_validate(
        {"name": "home", "description": "A house.", "levels": LEVELS, **extra}
    )


def verdict(label: str, level: str, *, persons: int = 1, wants: str = "no") -> dict[str, Any]:
    return {"policy": "home", "alert": level != "none", "label": label, "level": level,
            "persons": persons, "confidence": 0.9, "owner_wants": wants}  # fmt: skip


ON = PreferencesConfig(enabled=True)


# --- ratings: usefulness, and what it says about the verdict ------------------------------


def test_a_rating_keeps_correctness_derivable() -> None:
    assert correctness(True, None) == "right", "useful means the verdict was right"
    assert correctness(False, "error") == "wrong", "the description was wrong"
    assert correctness(False, "unimportant") == "right", "right, but not needed"
    for reason in ("ours", "animal", "passing", "other"):
        assert correctness(False, reason) == "wrong", "as these reasons were before"
    assert correctness(False, None) is None, "not useful without a reason: not known"


def test_old_answers_read_as_they_were_stored() -> None:
    right = read({"answer": "right", "at": 5.0})
    assert right is not None and right.useful is True and right.correct is True
    assert right.said is False, "inferred from an answer given before useful / not useful"
    wrong = read({"answer": "wrong", "reason": "unimportant"})
    assert wrong is not None and wrong.correct is False, "a 👎 then stays a 👎 for eval"
    assert wrong.useful is False
    new = read({"answer": "right", "useful": False, "reason": "unimportant"})
    assert new is not None and new.said and new.correct is True and new.useful is False
    assert read({"answer": "unsure"}) is None and read(None) is None
    assert read({}, "up") is not None, "the event's feedback is the last resort"
    staged = read({"answer": "right", "test": True})
    assert staged is not None and staged.test and staged.example is None


# --- the guarantees ----------------------------------------------------------------------


def test_a_critical_alert_is_never_silenced_by_a_preference_or_a_rule() -> None:
    home = policy()
    for label in ("door_or_gate_attempt", "car_tampering"):
        found = lowering(home, verdict(label, "critical", wants="no"), None, "street", NOON,
                         settings=ON)  # fmt: skip
        assert found == {"by": "preference", "kept": "critical"}
        assert digest_bound({"lowered": found}) is None, "it wakes as the policy says"
    raised = verdict("person_at_house", "critical")  # the recurrence rule raised it
    assert protected(home, raised, None, NOON, settings=ON) == "critical"
    with pytest.raises(ValueError, match="wakes always"):
        policy(digest_only=[{"scenario": "door_or_gate_attempt"}])


def test_a_stranger_at_night_always_wakes_and_ours_may_not() -> None:
    home = policy()
    night = verdict("person_at_house", "elevated")
    found = lowering(home, night, None, "yard", MIDNIGHT, settings=ON)
    assert found is not None and found["kept"] == "stranger_at_night"
    unreadable = known_people("unclear")
    assert protected(home, night, unreadable, MIDNIGHT, settings=ON) == "stranger_at_night"
    counted_more = verdict("person_at_house", "elevated", persons=2)
    assert protected(home, counted_more, known_people("known"), MIDNIGHT, settings=ON) == (
        "stranger_at_night"
    ), "the judge saw more people than were recognised"
    assert protected(home, night, known_people("known"), MIDNIGHT, settings=ON) is None
    assert protected(home, night, None, NOON, settings=ON) is None, "by day it may be lowered"
    nobody = verdict("person_at_house", "elevated", persons=0)
    assert protected(home, nobody, None, MIDNIGHT, settings=ON) is None


def test_a_preference_only_ever_sends_an_alert_to_the_digest() -> None:
    home = policy()
    day = lowering(home, verdict("person_at_house", "elevated"), None, "street", NOON,
                   settings=ON)  # fmt: skip
    assert day == {"by": "preference"} and digest_bound({"lowered": day}) == day
    wanted = verdict("person_at_house", "elevated", wants="yes")
    assert lowering(home, wanted, None, "street", NOON, settings=ON) is None
    quiet = verdict("passer_by", "none", wants="yes")
    assert lowering(home, quiet, None, "street", NOON, settings=ON) is None, "never raised"
    off = PreferencesConfig(enabled=True, lower=False)
    assert lowering(home, verdict("person_at_house", "elevated"), None, "x", NOON,
                    settings=off) is None  # fmt: skip
    assert lowering(home, verdict("person_at_house", "elevated"), None, "x", NOON,
                    settings=PreferencesConfig()) is None, "off by default"  # fmt: skip
    kept = PreferencesConfig(enabled=True, protect=["elevated"])
    found = lowering(home, verdict("person_at_house", "elevated"), None, "x", NOON,
                     settings=kept)  # fmt: skip
    assert found is not None and found["kept"] == "protected"


def test_a_digest_only_rule_covers_its_scenario_camera_and_hours() -> None:
    home = policy(digest_only=[{"scenario": "person_at_house", "cameras": ["street"],
                                "hours": "07:00-21:00"}])  # fmt: skip
    base = verdict("person_at_house", "elevated", wants="yes")
    found = lowering(home, base, None, "street", NOON, settings=PreferencesConfig())
    assert found is not None and found["by"] == "rule" and "kept" not in found
    assert lowering(home, base, None, "yard", NOON, settings=PreferencesConfig()) is None
    evening = datetime(2026, 11, 18, 21, 30).timestamp()
    assert lowering(home, base, None, "street", evening, settings=PreferencesConfig()) is None


async def _noop(_kind: str, _payload: dict[str, Any]) -> None:
    return None


@dataclass
class ScriptedJudge:
    verdict: Verdict
    seen: list[Case] = field(default_factory=list)
    name: str = "vlm-local"
    description: str = "scripted"

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        self.seen.append(case)
        return self.verdict


@dataclass
class FixedMemory:
    examples: PreferenceText
    enabled: bool = True

    async def for_camera(self, camera: str) -> PreferenceText | None:
        return self.examples


async def _judged(tmp_path: Path, answer: Verdict, *, at: float) -> tuple[EventRow, Case]:
    config = VidetteConfig.model_validate(
        {
            "storage": {"media_dir": str(tmp_path / "m"), "database": str(tmp_path / "v.db")},
            "understanding": {"preferences": {"enabled": True}},
            "policies": [{"name": "home", "description": "A house.", "levels": LEVELS}],
        }
    )
    db = Database(config.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    intake = EventIntake(db, bus, media_dir=config.storage.media_dir)
    judge = ScriptedJudge(answer)

    async def local() -> VlmBackend:
        return VlmBackend.local

    memory = FixedMemory(PreferenceText(("day, a person tries the gate",),
                                        ("day, a neighbour walks a dog past",)))  # fmt: skip
    worker = VerdictWorker(
        config, bus, db, emit=_noop, backend=local, judges=lambda _b: judge,
        media_dir=config.storage.media_dir, clock=lambda: at + 30,
        preferences=memory,  # type: ignore[arg-type]
    )  # fmt: skip
    item = Incident(source="clip-folder", source_id=f"clips/yard-{at}.mp4", camera="yard",
                    started_at=at, ended_at=at + 20)  # fmt: skip
    await intake.handle("incident.closed", item.model_dump(mode="json"))
    row = await worker.handle(item)
    assert row is not None
    await db.close()
    return row, judge.seen[0]


async def test_the_worker_lowers_by_day_and_keeps_a_critical_one(tmp_path: Path) -> None:
    unwanted = Verdict(
        alert=True, label="person_at_house", level="elevated", persons=1, confidence=0.9,
        rationale="A person at the gate.", owner_wants="no",
    )  # fmt: skip
    row, case = await _judged(tmp_path / "a", unwanted, at=NOON)
    assert case.preferences is not None and case.preferences.useful, "both kinds go to judges"
    assert row.state == "confirmed", "never dropped: the event stays an alert, in the digest"
    assert row.intent is not None and row.intent["lowered"] == {"by": "preference"}
    assert row.intent["verdicts"][0]["owner_wants"] == "no"
    critical = unwanted.model_copy(update={"label": "door_or_gate_attempt", "level": "critical"})
    row, _case = await _judged(tmp_path / "b", critical, at=NOON)
    assert row.intent is not None and row.intent["lowered"]["kept"] == "critical"


async def test_a_lowered_alert_wakes_nobody_and_the_digest_lists_it(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    lowered = await event(b, "20260115-101500", scenario="person_at_house", level="elevated",
                          extra={"lowered": {"by": "preference"}})  # fmt: skip
    assert await alert(b, lowered) == [], "no alert: the digest"
    kept = await event(b, "20260115-101600", extra={"lowered": {"by": "preference",
                                                                "kept": "critical"}})  # fmt: skip
    assert len(await alert(b, kept)) == 1, "a protected one wakes as the policy says"
    day = await b.service.day(OWNER)
    [item] = day.notable
    assert "похоже на ненужные вам" in item.title
    await b.db.close()


# --- what the judges hear ----------------------------------------------------------------


async def test_both_judges_hear_the_examples_apart_from_the_policy(tmp_path: Path) -> None:
    config = VidetteConfig.model_validate(
        {
            "understanding": {
                "vlm": {"backend": "local", "local": {"model": "fake-vlm"}},
                "preferences": {"enabled": True, "local_chars": 60},
            },
            "policies": [{"name": "home", "description": "A house.", "levels": LEVELS}],
        }
    )
    answer = {"scenario": "person_at_house", "description": "A person at the gate.",
              "persons": 1, "first_person_frame": 1, "subject_frames": [1],
              "owner_wants": "no", "confidence": 0.8}  # fmt: skip
    fake = FakeVlmApi(answer=lambda _t, _i, _b: answer)
    http = httpx.AsyncClient(transport=fake.transport(), base_url="http://localhost:11434")
    client = VlmClient(endpoint_for(config, VlmBackend.local), ledger=MemoryLedger(), http=http)
    judge = VlmJudge(client, preference_chars=config.understanding.preferences.local_chars)
    frame = tmp_path / "f.jpg"
    frame.write_bytes(bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffd9"))
    examples = PreferenceText(
        ("day, a person tries the gate", "night, a person climbs the fence"),
        ("day, a car drives past", "day, a neighbour walks a dog past the gate, slowly"),
    )
    case = Case(Incident(source="t", source_id="1", camera="yard", started_at=0),
                media=(frame,), preferences=examples)  # fmt: skip
    found = await judge.judge(case, policy_text(config.policies[0]))
    assert found.owner_wants == "no" and found.label == "person_at_house" and found.alert
    body = fake.requests[0]["body"]
    prompt = json.dumps(body["messages"], ensure_ascii=False)
    head = "The owner's preferences learned from feedback"
    assert head in prompt and prompt.index(head) > prompt.index("Level critical"), "apart"
    assert "they never change the scenario" in prompt
    block = preferences_block(examples, 60)
    assert block is not None and "tries the gate" in block and "drives past" in block
    assert "climbs the fence" not in block, "newest first, one of each in turn, within budget"
    assert "climbs the fence" in (preferences_block(examples, 900) or "")
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["owner_wants"]["enum"] == ["yes", "no", "unsure"]
    silent = VlmJudge(client)  # no budget: no examples, the answer is not asked
    await silent.judge(case, policy_text(config.policies[0]))
    later = json.dumps(fake.requests[-1]["body"]["messages"], ensure_ascii=False)
    assert head not in later
    assert "owner_wants" not in fake.requests[-1]["body"]["response_format"]["json_schema"][
        "schema"]["properties"]  # fmt: skip
    await http.aclose()


def _rated_row(
    n: int,
    *,
    camera: str = "street",
    useful: bool | None,
    reason: str | None = None,
    label: str = "person_at_house",
    level: str = "elevated",
    rationale: str = "A person walks along the fence.",
    at: float = NOON,
    old_answer: str | None = None,
    persons: int = 1,
) -> EventRow:
    review: dict[str, Any] = {"at": at + n}
    if old_answer is not None:
        review["answer"] = old_answer
        if reason:
            review["reason"] = reason
    else:
        assert useful is not None
        review.update(useful=useful, answer=correctness(useful, reason) or "unsure")
        if reason:
            review["reason"] = reason
    feedback = "up" if (useful if old_answer is None else old_answer == "right") else "down"
    intent = {"verdicts": [{**verdict(label, level, persons=persons), "rationale": rationale}],
              "review": review}  # fmt: skip
    return EventRow(
        id=f"ev{n}", camera=camera, started_at=at + n, ended_at=at + n + 10,
        state="confirmed", kinds=[], zones=[], geometry={}, summary=rationale, intent=intent,
        policy="home", feedback=feedback, snapshot_path=None, clip_path=None,
        favorite=False, source="clip-folder", source_ref=None,
    )  # fmt: skip


def test_examples_are_short_scrubbed_and_never_from_a_wrong_description() -> None:
    rows = [
        _rated_row(1, useful=True, rationale="Sam opens the gate of car XYZ 123."),
        _rated_row(2, useful=False, reason="unimportant", rationale="A courier rings."),
        _rated_row(3, useful=False, reason="error", rationale="A person climbs the wall."),
        _rated_row(4, useful=False, reason="ours", rationale="A person at the car."),
        _rated_row(
            5,
            useful=None,
            old_answer="wrong",
            reason="passing",
            rationale="A person walks past the gate.",
        ),
        _rated_row(6, useful=True, camera="yard", rationale="A person at night."),
    ]
    found = examples_from(rows, ON, ["Sam"])
    street = found["street"]
    assert street.useful == ("day, someone opens the gate of car a plate",)
    assert street.not_needed == ("day, A person walks past the gate", "day, A courier rings")
    assert "climbs the wall" not in str(found) and "at the car" not in str(found)
    assert found["yard"].useful == ("day, A person at night",)
    limited = examples_from(rows * 3, PreferencesConfig(enabled=True, examples=1), [])
    assert len(limited["street"].not_needed) == 1
    assert scrub("Мужчина у XYZ 123 и Сэм", ["Сэм"]) == "Мужчина у a plate и someone"


async def test_the_memory_reads_ratings_and_forgets_on_a_new_one(tmp_path: Path) -> None:
    config = VidetteConfig.model_validate(
        {
            "storage": {"database": str(tmp_path / "v.db"), "media_dir": str(tmp_path / "m")},
            "understanding": {"preferences": {"enabled": True}},
        }
    )
    db = Database(config.storage.database)
    await db.connect()
    now = NOON + 3600  # a fixed hour of the day: the example reads "day" whenever this runs
    memory = PreferenceMemory(config, db, clock=lambda: now)
    assert await memory.for_camera("street") is None
    row = _rated_row(1, useful=True, at=now - 3600)
    await db.insert_event(row.id, row.camera, row.started_at, "confirmed", [], [], {},
                          intent=row.intent, policy="home")  # fmt: skip
    await db.set_event_feedback(row.id, "up")
    assert await memory.for_camera("street") is None, "kept for a minute"
    memory.forget()
    found = await memory.for_camera("street")
    assert found is not None and found.useful == ("day, A person walks along the fence",)
    await db.close()


# --- suggestions -------------------------------------------------------------------------


def _config(tmp_path: Path, **preferences: Any) -> VidetteConfig:
    return VidetteConfig.model_validate(
        {
            "storage": {"database": str(tmp_path / "v.db"), "media_dir": str(tmp_path / "m")},
            "understanding": {"preferences": {"enabled": True, **preferences}},
            "policies": [{"name": "home", "description": "A house.", "levels": LEVELS}],
        }
    )


def test_a_clear_pattern_becomes_a_suggestion_and_a_useful_one_stops_it(tmp_path: Path) -> None:
    config = _config(tmp_path)
    nine = [_rated_row(n, useful=False, reason="unimportant") for n in range(9)]
    [found] = find(config, nine, now=NOON + 100)
    assert (found.scenario, found.camera, found.daypart, found.rated) == (
        "person_at_house", "street", "day", 9)  # fmt: skip
    assert found.hours == day_hours(config.understanding.preferences.night) == "07:00-21:00"
    assert found.rule().cameras == ["street"]
    assert find(config, [*nine, _rated_row(20, useful=True)], now=NOON + 100) == []
    assert find(config, nine[:7], now=NOON + 100) == [], "too few"
    ours = [_rated_row(n, useful=False, reason="ours") for n in range(9)]
    assert find(config, ours, now=NOON + 100) == [], "ours: the face check's job, not a rule's"
    wrong = [_rated_row(n, useful=False, reason="error") for n in range(9)]
    assert find(config, wrong, now=NOON + 100) == [], "a wrong description: the judge's"
    [mixed] = find(config, [*nine[:8], *ours[:3]], now=NOON + 100)
    assert (mixed.actionable, mixed.rated) == (8, 11), "other reasons neither count nor stop"
    critical = [_rated_row(n, useful=False, reason="unimportant", label="door_or_gate_attempt",
                           level="critical") for n in range(9)]  # fmt: skip
    assert find(config, critical, now=NOON + 100) == [], "never for a critical scenario"
    night = [_rated_row(n, useful=False, reason="passing", at=MIDNIGHT) for n in range(9)]
    assert find(config, night, now=MIDNIGHT + 100) == [], "strangers at night stay protected"


CONFIG_TEXT = """\
# the household's config
storage:
  database: {db}
  media_dir: {media}
policies:
  - name: home   # the only policy
    description: A house.
    levels:
      critical:
        wake: always
        scenarios:
          door_or_gate_attempt: tries the gate
      elevated:
        wake: unless_known
        scenarios:
          person_at_house: a person at the gate   # keep this comment
notifications: {{}}
"""


def test_apply_writes_one_line_backs_up_validates_and_undoes(tmp_path: Path) -> None:
    path = tmp_path / "serve.yaml"
    path.write_text(CONFIG_TEXT.format(db=tmp_path / "v.db", media=tmp_path / "m"))
    path.chmod(0o600)
    before = path.read_text()
    rule = DigestRuleConfig(scenario="person_at_house", cameras=["street"], hours="07:00-21:00",
                            note="9 rated, none useful")  # fmt: skip
    backup = add_rule(path, "home", rule, env={})
    assert backup.read_text() == before and backup.name.startswith("serve.yaml.bak-")
    after = path.read_text()
    assert "# keep this comment" in after and "# the household's config" in after
    assert (path.stat().st_mode & 0o777) == 0o600
    loaded = yaml.safe_load(after)["policies"][0]["digest_only"]
    assert loaded == [{"scenario": "person_at_house", "cameras": ["street"],
                       "hours": "07:00-21:00", "note": "9 rated, none useful"}]  # fmt: skip
    assert validate_config_text(after, {}).valid
    second = DigestRuleConfig(scenario="person_at_house", cameras=["yard"])
    add_rule(path, "home", second, env={})
    assert len(yaml.safe_load(path.read_text())["policies"][0]["digest_only"]) == 2
    remove_rule(path, "home", second, env={})
    remove_rule(path, "home", rule, env={})
    assert path.read_text() == before, "undo leaves the file as it was"
    with pytest.raises(ApplyError, match="wakes always"):
        critical = DigestRuleConfig.model_construct(
            scenario="door_or_gate_attempt", cameras="all", hours=None, note=None
        )
        add_rule(path, "home", critical, env={})
    assert path.read_text() == before, "an invalid change leaves the file untouched"
    with pytest.raises(ApplyError, match="not in the config"):
        insert_rule(before, "garage", rule)


async def test_a_suggestion_is_proposed_applied_on_a_tap_and_undone(tmp_path: Path) -> None:
    path = tmp_path / "serve.yaml"
    b: Bot = await bot(tmp_path)
    path.write_text(CONFIG_TEXT.format(db=tmp_path / "v.db", media=tmp_path / "media"))
    settings = b.config.understanding.preferences
    settings.enabled, settings.suggest = True, False  # asked by hand below, not after a tap
    b.service.suggestions.config_path = path
    b.clock[0] = NOON
    for n in range(9):
        b.clock[0] += 600  # apart: alerts within `collapse` fold into one message
        event_id = await event(b, f"20261118-12{n:02d}00", scenario="person_at_house",
                               level="elevated", started=b.clock[0] - 60)  # fmt: skip
        [row] = await alert(b, event_id)
        await b.service.handle_update(callback(b, row, "no", update_id=10 * n + 1))
        await b.service.handle_update(callback(b, row, "r:unimportant", update_id=10 * n + 2))
    settings.suggest = True
    proposed = await b.service.suggestions.check()
    assert proposed is not None and proposed.rated == 9
    message = b.fake.last("sendMessage").params
    assert message["chat_id"] == OWNER and message["disable_notification"] is True
    assert "Предложение" in message["text"] and "полезных ни одной" in message["text"]
    assert "верно, но не нужно" not in message["text"] and "не нужно 9" in message["text"]
    data = message["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert data.startswith("s:") and data.endswith(":a")
    assert await b.service.suggestions.check() is None, "one open proposal at a time"
    assert "digest_only" not in path.read_text(), "nothing changes without a tap"

    sent_id = message.get("message_id", 1)
    tap = {
        "update_id": 500,
        "callback_query": {
            "id": "cb", "from": {"id": OWNER}, "data": data,
            "message": {"message_id": sent_id, "chat": {"id": OWNER}},
        },
    }  # fmt: skip
    await b.service.handle_update(tap)
    assert "Применено" in b.fake.last("editMessageText").params["text"]
    home = b.config.policies[0]
    assert [r.scenario for r in home.digest_only] == ["person_at_house"], "in force at once"
    assert "digest_only" in path.read_text()
    assert list(tmp_path.glob("serve.yaml.bak-*-preference"))
    undo = b.fake.last("editMessageText").params["reply_markup"]["inline_keyboard"][0][0]
    tap["callback_query"]["data"] = undo["callback_data"]  # type: ignore[index]
    await b.service.handle_update(tap)
    assert home.digest_only == [] and "digest_only" not in path.read_text()
    assert "Отменено" in b.fake.last("editMessageText").params["text"]
    await b.db.close()


# --- the numbers -------------------------------------------------------------------------


def test_useful_rate_by_camera_scenario_and_time_of_day() -> None:
    rows = [
        _rated_row(1, useful=True),
        _rated_row(2, useful=False, reason="unimportant"),
        _rated_row(3, useful=None, old_answer="wrong", reason="passing", camera="yard"),
        _rated_row(4, useful=False, reason="error", at=MIDNIGHT),
    ]
    found = metrics.tally(metrics.rated_events(rows))
    assert found.total.text() == "1/4" and found.inferred == 1
    assert found.by_camera["street"].text() == "1/3" and found.by_camera["yard"].text() == "0/1"
    assert found.by_time["afternoon"].text() == "1/3" and found.by_time["evening"].text() == "0/1"
    assert found.reasons == {"unimportant": 1, "passing": 1, "error": 1}


async def test_status_says_how_useful_the_alerts_were(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    first = await event(b, "20260115-101500", scenario="person_at_house", level="elevated")
    [row] = await alert(b, first)
    await b.service.handle_update(callback(b, row, "ok"))
    text = await b.service.status_text()
    assert "Полезность" in text and "Всего: 1/1 · 1/1" in text
    assert "По камерам: Дверь 1/1 · 1/1" in text and "По времени суток:" in text
    await b.db.close()


# --- vidette eval alerts keeps working ---------------------------------------------------


async def test_eval_reads_old_and_new_ratings_side_by_side(tmp_path: Path) -> None:
    database = await seeded(
        tmp_path,
        {
            "a-old-right": [{"answer": "right"}],
            "b-old-wrong": [{"answer": "wrong", "reason": "unimportant"}],
            "c-useful": [{"answer": "right", "useful": True}],
            "d-not-needed": [{"answer": "right", "useful": False, "reason": "unimportant"}],
            "e-error": [{"answer": "wrong", "useful": False, "reason": "error"}],
            "f-no-reason": [{"answer": "unsure", "useful": False}],
        },
    )  # fmt: skip
    alerts = build_set(database)
    by = {Path(a.clip or "").stem: a for a in alerts}
    assert (by["a-old-right"].truth, by["a-old-right"].useful) == ("right", True)
    assert by["a-old-right"].useful_said is False, "inferred from an old answer"
    assert (by["b-old-wrong"].truth, by["b-old-wrong"].useful) == ("wrong", False), (
        "an old 👎 stays a 👎: the numbers before and after compare"
    )
    assert (by["c-useful"].truth, by["c-useful"].useful) == ("right", True)
    assert (by["d-not-needed"].truth, by["d-not-needed"].useful) == ("right", False)
    assert by["d-not-needed"].reasons == ("unimportant",)
    assert (by["e-error"].truth, by["e-error"].useful) == ("wrong", False)
    assert (by["f-no-reason"].truth, by["f-no-reason"].useful) == ("unknown", False)

    write_set(alerts, tmp_path / "out")
    assert read_set(tmp_path / "out") == alerts
    old = json.loads((tmp_path / "out" / "set.json").read_text())
    for item in old["alerts"]:  # a set written before ADR-0033 has neither key
        item.pop("useful"), item.pop("useful_said")
    (tmp_path / "out" / "set.json").write_text(json.dumps(old))
    again = {Path(a.clip or "").stem: a for a in read_set(tmp_path / "out")}
    assert again["a-old-right"].useful is True and again["e-error"].useful is False

    results = [Replayed(a.event_id, fires=a.truth == "right", state="confirmed") for a in alerts]
    found = score(alerts, results)
    assert (found.right, found.right_fire, found.wrong, found.wrong_fire) == (3, 3, 2, 0)
    assert (found.unknown, found.useful, found.useful_fire) == (1, 2, 2)
    assert (found.not_useful, found.not_useful_fire) == (4, 1), "right but not needed fired"
    report = render(alerts, results, fingerprint="abc", judge="stub")
    assert "right alerts that would still fire (recall):   3/3" in report
    assert "not useful alerts that would still fire:       1/4" in report
    assert "useful rate of the rated alerts" in report and "by time of day:" in report
    usefulness = "\n".join(render_usefulness(alerts, now=time.time()))
    assert "in all" in usefulness and "2/6" in usefulness


def test_eval_routing_applies_digest_only_rules(tmp_path: Path) -> None:
    config = VidetteConfig.model_validate(
        {
            "policies": [
                {
                    "name": "home",
                    "description": "A house.",
                    "levels": LEVELS,
                    "digest_only": [{"scenario": "person_at_house"}],
                }
            ]
        }
    )
    row = _rated_row(1, useful=False, reason="unimportant")
    assert would_wake(config, row) == (False, "digest")
    critical = _rated_row(2, useful=True, label="door_or_gate_attempt", level="critical")
    assert would_wake(config, critical) == (True, "alert")
    assert isinstance(RatedAlert.from_json({"event_id": "x", "camera": "c", "at": 1.0,
                                            "truth": "right"}).useful, bool)  # fmt: skip


def test_opinions_side_by_side_lists_disagreements_and_scores_usefulness() -> None:
    """`--opinions` on alerts that carry the camera's own detector (a dict): it used to
    crash when the two judges disagreed (an alert was used as a dict key)."""
    alerts = [
        RatedAlert("e1", "street", NOON, None, "right", camera_ai={"people": True},
                   useful=True),
        RatedAlert("e2", "street", NOON + 60, None, "right", reasons=("unimportant",),
                   camera_ai={"people": False}, useful=False),
    ]  # fmt: skip
    pairs: list[tuple[RatedAlert, dict[str, bool | None] | None]] = [
        (alerts[0], {"cloud": True, "local": False}),
        (alerts[1], {"cloud": True, "local": True}),
    ]
    text = "\n".join(render_side_by_side(pairs, source="test"))
    assert "where they disagreed:" in text and "e1" in text.split("where they disagreed:")[1]
    assert "by usefulness: who decides" in text
