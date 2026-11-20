"""Two judges (ADR-0027): `understanding.judge.mode` local / cloud / compare and `decides`
either / cloud / local; the local model's second opinion in compare mode, never waited
for; the alert's one line; the record in /status; `vidette eval alerts --opinions`.

Every judge here is a scripted fake: no model, no network, no key."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from test_clipfolder import collected_clip
from test_eval_alerts import LEVELS, seeded
from test_eval_alerts import config as alerts_config

from vidette.__main__ import main
from vidette.clipfolder import clip_incident
from vidette.core.config import ClipFolderConfig, VidetteConfig, VlmBackend
from vidette.core.events import InProcessEventBus
from vidette.core.incidents import Incident
from vidette.db import Database, EventRow
from vidette.eval.dataset import load_dataset
from vidette.events.intake import EventIntake
from vidette.telegram import i18n
from vidette.telegram import text as say
from vidette.verdicts import compare
from vidette.verdicts.base import Case, LevelText, Opinion, PolicyText, Verdict
from vidette.verdicts.routed import RoutedJudge, arbitrate, choose, routed
from vidette.verdicts.worker import VerdictWorker

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE = REPO_ROOT / "datasets" / "synthetic-sample"
PERSON = {"class": "now", "reason": "person", "why": "a person"}
CAR = {"class": "now", "reason": "vehicle", "why": "a vehicle moves"}
POLICY = PolicyText(
    "home",
    "a house",
    levels=(
        LevelText("critical", True, (("door_try", "someone tries the door"),)),
        LevelText("elevated", True, (("at_house", "someone at the door"),)),
        LevelText("none", False, (("passer_by", "someone walks past"),)),
    ),
    min_confidence=0.5,
)


@dataclass
class FakeJudge:
    name: str
    answer: Callable[[Case], Verdict]
    seen: list[Case] = field(default_factory=list)

    @property
    def description(self) -> str:
        return self.name

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        self.seen.append(case)
        return self.answer(case)


def v(label: str, level: str | None = None, *, alert: bool = True, conf: float = 0.9) -> Verdict:
    return Verdict(alert=alert, label=label, level=level, confidence=conf, persons=1,
                   rationale=label, vlm_calls=1, cost_usd=0.001)  # fmt: skip


ALERT = v("door_try", "critical")
ELEVATED = v("at_house", "elevated")
QUIET = v("passer_by", "none", alert=False)
UNSURE = Verdict(alert=False, abstained=True, rationale="unsure: dark", vlm_calls=1)
FAILED = Verdict(alert=False, abstained=True, error="timeout", rationale="timeout: none")
WEAK = v("door_try", "critical", conf=0.3)  # below the policy's sensitivity


def a_case(triage: dict[str, Any] | None, *, partial: bool = False) -> Case:
    dataset = load_dataset(SAMPLE)
    case = dataset.case(dataset.labels.entries[0])
    incident = case.incident.model_copy(update={"partial": partial})
    return dataclasses.replace(case, incident=incident, triage=triage)


# --- the config ----------------------------------------------------------------------------


def test_the_judge_section_has_two_options_and_sane_defaults() -> None:
    plain = VidetteConfig.model_validate({})
    assert (plain.understanding.judge.mode, plain.understanding.judge.decides) == (
        "local",
        "either",
    )
    assert not plain.understanding.judge.two_judges
    with pytest.raises(ValueError, match="cloud_for became mode"):
        VidetteConfig.model_validate({"understanding": {"judge": {"cloud_for": "none"}}})
    with pytest.raises(ValueError, match="Input should be 'either', 'cloud' or 'local'"):
        VidetteConfig.model_validate({"understanding": {"judge": {"decides": "claude"}}})


# --- who decides -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cloud", "local", "decides", "chosen"),
    [
        # either: an alert from either counts; the higher level when both alert
        (QUIET, ALERT, "either", "local"),
        (ALERT, QUIET, "either", "cloud"),
        (ELEVATED, ALERT, "either", "local"),
        (ALERT, ELEVATED, "either", "cloud"),
        (QUIET, QUIET, "either", "cloud"),
        (UNSURE, QUIET, "either", "local"),
        (FAILED, UNSURE, "either", "local"),
        (QUIET, WEAK, "either", "cloud"),  # a weak alert does not count
        # a judge ranked above decides, unless it has no opinion
        (QUIET, ALERT, "cloud", "cloud"),
        (ALERT, QUIET, "cloud", "cloud"),
        (UNSURE, ALERT, "cloud", "local"),
        (FAILED, ALERT, "cloud", "local"),
        (QUIET, ALERT, "local", "local"),
        (ALERT, QUIET, "local", "local"),
        (ALERT, FAILED, "local", "cloud"),
    ],
)  # fmt: skip
def test_who_decides(cloud: Verdict, local: Verdict, decides: Any, chosen: str) -> None:
    assert choose(cloud, local, decides, POLICY) == chosen
    verdict = arbitrate(cloud, local, decides, POLICY)
    assert verdict.route == f"{chosen} (both judged, {decides} decides)"
    assert [o.judge for o in verdict.opinions] == ["cloud", "local"]
    assert verdict.vlm_calls == cloud.vlm_calls + local.vlm_calls


def test_both_opinions_are_kept_with_what_each_said() -> None:
    verdict = arbitrate(QUIET, ALERT, "either", POLICY)
    cloud, local = verdict.opinions
    assert (cloud.alert, cloud.label, local.alert, local.label) == (
        False, "passer_by", True, "door_try",
    )  # fmt: skip
    assert verdict.alert and verdict.label == "door_try"
    assert verdict.cost_usd == pytest.approx(0.002)
    failed = arbitrate(FAILED, ALERT, "cloud", POLICY).opinions[0]
    assert failed.error == "timeout" and not failed.abstained and not failed.answered
    unsure = arbitrate(UNSURE, ALERT, "cloud", POLICY).opinions[0]
    assert unsure.abstained and unsure.error is None and not unsure.answered


# --- the router in each mode -------------------------------------------------------------


async def test_compare_answers_with_the_cloud_now_and_asks_the_local_model_later() -> None:
    local = FakeJudge("vlm-local", lambda _c: ALERT)
    cloud = FakeJudge("vlm-cloud", lambda _c: QUIET)
    judge = RoutedJudge(local, cloud, frozenset({"person"}), mode="compare")
    verdict = await judge.judge(a_case(PERSON), POLICY)
    assert verdict.label == "passer_by" and verdict.route == "cloud (local pending)"
    assert [(o.judge, o.pending) for o in verdict.opinions] == [("cloud", False), ("local", True)]
    assert not local.seen  # the cloud's verdict never waits for the local model
    second = await judge.judge(dataclasses.replace(a_case(PERSON), second_opinion=True), POLICY)
    assert second.label == "door_try" and second.route == "local: second opinion"
    assert len(local.seen) == 1 and len(cloud.seen) == 1 and judge.status.second == 1
    # an early window: the cloud alone, its whole clip gets both
    early = await judge.judge(a_case(PERSON, partial=True), POLICY)
    assert early.route == "cloud" and not early.opinions


async def test_compare_when_the_cloud_cannot_answer_judges_locally_at_once() -> None:
    local = FakeJudge("vlm-local", lambda _c: ALERT)
    cloud = FakeJudge("vlm-cloud", lambda _c: FAILED)
    judge = RoutedJudge(local, cloud, frozenset({"person"}), mode="compare")
    verdict = await judge.judge(a_case(PERSON), POLICY)
    assert verdict.alert and verdict.route == "local: cloud timeout"
    assert [(o.judge, o.error) for o in verdict.opinions] == [("cloud", "timeout"), ("local", None)]
    assert judge.status.fallbacks == 1


async def test_a_paid_model_switched_off_leaves_one_judge_and_no_line() -> None:
    off = Verdict(alert=False, abstained=True, error="off", rationale="off: switched off")
    local = FakeJudge("vlm-local", lambda _c: ALERT)
    cloud = FakeJudge("vlm-cloud", lambda _c: off)
    for decides in ("either", "local"):
        judge = RoutedJudge(local, cloud, frozenset({"person"}), mode="compare", decides=decides)
        verdict = await judge.judge(a_case(PERSON), POLICY)
        assert verdict.alert and verdict.route == "local: cloud off" and not verdict.opinions
    checked = await RoutedJudge(local, cloud, frozenset({"person"})).judge(a_case(CAR), POLICY)
    assert checked.alert and not checked.opinions


async def test_compare_with_the_local_model_deciding_waits_for_both() -> None:
    local = FakeJudge("vlm-local", lambda _c: QUIET)
    cloud = FakeJudge("vlm-cloud", lambda _c: ALERT)
    judge = RoutedJudge(local, cloud, frozenset({"person"}), mode="compare", decides="local")
    verdict = await judge.judge(a_case(PERSON), POLICY)
    assert not verdict.alert and verdict.route == "local (both judged, local decides)"
    assert len(local.seen) == len(cloud.seen) == 1


async def test_cloud_mode_has_one_opinion_on_candidates_and_two_on_checked_alerts() -> None:
    local = FakeJudge("vlm-local", lambda _c: ALERT)
    cloud = FakeJudge("vlm-cloud", lambda _c: QUIET)
    judge = RoutedJudge(local, cloud, frozenset({"person"}), mode="cloud", decides="cloud")
    candidate = await judge.judge(a_case(PERSON), POLICY)
    assert candidate.route == "cloud" and not candidate.opinions and not local.seen
    checked = await judge.judge(a_case(CAR), POLICY)
    assert not checked.alert and checked.route == "cloud: checked a local alert (door_try)"
    assert len(checked.opinions) == 2


def test_the_router_is_built_for_cloud_and_compare_only() -> None:
    def make(backend: VlmBackend) -> FakeJudge:
        return FakeJudge(f"vlm-{backend.value}", lambda _c: QUIET)

    def with_mode(mode: str, decides: str = "either") -> VidetteConfig:
        return VidetteConfig.model_validate(
            {"understanding": {"vlm": {"cloud": {"preset": "anthropic"}},
                               "judge": {"mode": mode, "decides": decides}}}
        )  # fmt: skip

    assert isinstance(routed(with_mode("local"), VlmBackend.local, make), FakeJudge)
    judge = routed(with_mode("compare", "cloud"), VlmBackend.local, make)
    assert isinstance(judge, RoutedJudge)
    assert (judge.mode, judge.decides) == ("compare", "cloud")
    assert isinstance(routed(with_mode("compare"), VlmBackend.cloud, make), FakeJudge)


# --- the worker: the second opinion ----------------------------------------------------------


def compare_config(tmp_path: Path, decides: str = "either") -> VidetteConfig:
    cfg = alerts_config(tmp_path)
    data = cfg.model_dump(mode="json", exclude_none=True)
    data["understanding"]["vlm"]["cloud"] = {"preset": "anthropic"}
    data["understanding"]["judge"] = {"mode": "compare", "decides": decides}
    return VidetteConfig.model_validate(data)


@dataclass
class Rig:
    worker: VerdictWorker
    db: Database
    published: list[tuple[str, dict[str, Any]]]
    incident: Incident
    row: EventRow
    local: FakeJudge
    cloud: FakeJudge


async def rig(
    tmp_path: Path, cloud: Verdict, local: Verdict, *, decides: str = "either",
    now: Callable[[], float] | None = None,
) -> Rig:  # fmt: skip
    cfg = compare_config(tmp_path, decides)
    db = Database(cfg.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    published: list[tuple[str, dict[str, Any]]] = []
    real_publish = bus.publish

    async def publish(topic: str, payload: dict[str, Any]) -> None:
        published.append((topic, payload))
        await real_publish(topic, payload)

    bus.publish = publish  # type: ignore[method-assign]
    intake = EventIntake(db, bus, media_dir=cfg.storage.media_dir)
    folder = ClipFolderConfig(path=tmp_path / "porch", camera="porch")
    incident = clip_incident(folder, collected_clip(tmp_path / "porch", "c1", camera="porch"))
    await intake.handle("incident.closed", incident.model_dump(mode="json"))
    row = await db.get_event_by_source(incident.source, incident.source_id)
    assert row is not None
    await db.update_event(row.id, intent={"triage": PERSON})
    published.clear()  # the intake's event.observed
    local_judge = FakeJudge("vlm-local", lambda _c: local)
    cloud_judge = FakeJudge("vlm-cloud", lambda _c: cloud)

    def make(backend: VlmBackend) -> FakeJudge:
        return local_judge if backend is VlmBackend.local else cloud_judge

    async def backend() -> VlmBackend:
        return VlmBackend.local

    async def emit(_kind: str, _payload: dict[str, Any]) -> None:
        return None

    worker = VerdictWorker(
        cfg, bus, db, emit=emit, backend=backend,
        judges=lambda b: routed(cfg, b, make), media_dir=cfg.storage.media_dir,
        max_age_s=math.inf if now is None else 900.0, **({"clock": now} if now else {}),
    )  # fmt: skip
    return Rig(worker, db, published, incident, row, local_judge, cloud_judge)


def opinions_of(row: EventRow | None) -> list[dict[str, Any]]:
    assert row is not None
    return list((row.intent or {})["verdicts"][0]["opinions"])


async def test_a_cloud_alert_goes_out_at_once_and_the_local_opinion_edits_it(
    tmp_path: Path,
) -> None:
    r = await rig(tmp_path, cloud=ALERT, local=QUIET)
    try:
        first = await r.worker.handle(r.incident)
        assert first is not None and first.state == "confirmed"
        assert [t for t, _p in r.published] == ["event.confirmed"]
        assert opinions_of(first)[1]["pending"] and not r.local.seen
        assert r.worker.second_backlog == 1
        assert await r.worker.drain_second_opinions() == 1
        after = await r.db.get_event(r.row.id)
    finally:
        await r.db.close()
    assert after is not None and after.state == "confirmed"  # either: the cloud's alert stays
    topic, payload = r.published[-1]
    assert topic == "event.updated" and payload["second_opinion"] is True
    cloud, local = opinions_of(after)
    assert (cloud["alert"], local["alert"], local["pending"]) == (True, False, False)
    assert len(r.local.seen) == 1 and r.local.seen[0].second_opinion
    assert r.local.seen[0].frames == r.cloud.seen[0].frames  # the same frames
    assert "second_finished" in (after.intent or {})["timeline"]
    assert r.worker.status.second_given == 1


async def test_with_either_a_late_local_alert_goes_out(tmp_path: Path) -> None:
    r = await rig(tmp_path, cloud=QUIET, local=ALERT)
    try:
        first = await r.worker.handle(r.incident)
        assert first is not None and first.state == "dismissed"
        await r.worker.drain_second_opinions()
        after = await r.db.get_event(r.row.id)
    finally:
        await r.db.close()
    assert after is not None and after.state == "confirmed" and after.policy == "home"
    assert [t for t, _p in r.published] == ["event.dismissed", "event.confirmed"]
    verdict = (after.intent or {})["verdicts"][0]
    assert verdict["label"] == "door_try" and verdict["route"].startswith("local (both judged")
    assert r.worker.status.second_alerts == 1


async def test_with_the_cloud_deciding_a_local_alert_is_only_kept(tmp_path: Path) -> None:
    r = await rig(tmp_path, cloud=QUIET, local=ALERT, decides="cloud")
    try:
        await r.worker.handle(r.incident)
        await r.worker.drain_second_opinions()
        after = await r.db.get_event(r.row.id)
    finally:
        await r.db.close()
    assert after is not None and after.state == "dismissed"
    assert [t for t, _p in r.published] == ["event.dismissed"]
    assert [o["alert"] for o in opinions_of(after)] == [False, True]


async def test_an_unsure_cloud_leaves_the_clip_to_the_local_model(tmp_path: Path) -> None:
    r = await rig(tmp_path, cloud=UNSURE, local=QUIET, decides="cloud")
    try:
        first = await r.worker.handle(r.incident)
        assert first is not None and first.state == "observed"
        await r.worker.drain_second_opinions()
        after = await r.db.get_event(r.row.id)
    finally:
        await r.db.close()
    assert after is not None and after.state == "dismissed"


async def test_with_the_cloud_deciding_a_late_local_alert_never_goes_out(tmp_path: Path) -> None:
    # One alert per event, the first verdict stands (owner, 20.11): an unsure cloud and a
    # local alert afterwards leave the clip undecided, nothing is sent, both are kept.
    r = await rig(tmp_path, cloud=UNSURE, local=ALERT, decides="cloud")
    try:
        first = await r.worker.handle(r.incident)
        assert first is not None and first.state == "observed"
        await r.worker.drain_second_opinions()
        after = await r.db.get_event(r.row.id)
    finally:
        await r.db.close()
    assert after is not None and after.state == "observed"
    assert "event.confirmed" not in [t for t, _p in r.published]
    assert [o["alert"] for o in opinions_of(after)] == [False, True]
    assert r.worker.status.second_alerts == 0


async def test_with_the_cloud_deciding_the_local_opinion_never_raises_an_alert(
    tmp_path: Path,
) -> None:
    # The cloud alerts at the elevated level; the local model's critical opinion is kept
    # beside it and the alert keeps its level: no second notification.
    elevated = ALERT.model_copy(update={"label": "person_at_house", "level": "elevated"})
    r = await rig(tmp_path, cloud=elevated, local=ALERT, decides="cloud")
    try:
        await r.worker.handle(r.incident)
        await r.worker.drain_second_opinions()
        after = await r.db.get_event(r.row.id)
    finally:
        await r.db.close()
    assert after is not None and after.state == "confirmed"
    verdict = (after.intent or {})["verdicts"][0]
    assert (verdict["label"], verdict["level"]) == ("person_at_house", "elevated")
    assert [t for t, _p in r.published] == ["event.confirmed", "event.updated"]


async def test_a_second_opinion_too_late_is_no_answer_and_the_alert_says_so(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    r = await rig(tmp_path, cloud=ALERT, local=QUIET, now=lambda: clock[0])
    try:
        ended = r.incident.ended_at or r.incident.started_at
        clock[0] = ended + 1.0
        await r.worker.handle(r.incident)
        clock[0] = ended + 3600.0
        assert await r.worker.drain_second_opinions() == 0
        after = await r.db.get_event(r.row.id)
    finally:
        await r.db.close()
    assert not r.local.seen
    local = opinions_of(after)[1]
    assert (local["pending"], local["error"]) == (False, "too_late")
    assert r.published[-1][0] == "event.updated" and r.published[-1][1]["second_opinion"]
    assert r.worker.status.second_missed == 1


async def test_a_restart_turns_opinions_still_pending_into_no_answer(tmp_path: Path) -> None:
    r = await rig(tmp_path, cloud=ALERT, local=QUIET)
    try:
        await r.worker.handle(r.incident)
        restarted = VerdictWorker(
            r.worker._config, InProcessEventBus(), r.db, emit=r.worker._emit,
            backend=r.worker._backend, judges=r.worker._judges,
            media_dir=r.worker._media_dir, clock=lambda: r.row.started_at + 60.0,
        )  # fmt: skip
        await restarted._unanswered_since_restart()
        after = await r.db.get_event(r.row.id)
    finally:
        await r.db.close()
    assert opinions_of(after)[1]["error"] == "restart"


async def test_the_judge_loop_never_waits_for_the_local_model(tmp_path: Path) -> None:
    """The local model takes its time on a loop of its own; the cloud's alert is out first."""
    release = asyncio.Event()
    r = await rig(tmp_path, cloud=ALERT, local=QUIET)

    async def slow(case: Case, policy: PolicyText) -> Verdict:
        r.local.seen.append(case)
        await release.wait()
        return QUIET

    r.local.judge = slow  # type: ignore[method-assign]
    try:
        first = await r.worker.handle(r.incident)
        assert first is not None and first.state == "confirmed"
        r.worker._second_ready = asyncio.Event()
        task = asyncio.create_task(r.worker._second_loop())
        r.worker._second_ready.set()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if r.local.seen:
                break
        assert r.worker.second_working and len(r.published) == 1
        release.set()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if len(r.published) == 2:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await r.db.close()
    assert r.published[-1][1].get("second_opinion") is True


# --- what the household sees -------------------------------------------------------------


@pytest.fixture
def russian() -> Any:
    i18n.use("ru")
    yield
    i18n.use("en")


def titles(label: str | None) -> str:
    return {"passer_by": "прохожий", "door_try": "у двери"}.get(label or "", "тихо")


def test_the_alert_line_in_plain_russian(russian: Any) -> None:
    def ops(*pairs: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"judge": "cloud", **pairs[0]}, {"judge": "local", **pairs[1]}]

    line = say.opinions_line(
        ops({"label": "passer_by"}, {"label": "door_try"}), cloud="Claude", title=titles
    )
    assert line == "Claude: прохожий · локальная: у двери"
    agree = say.opinions_line(
        ops({"label": "door_try"}, {"label": "door_try"}), cloud="Claude", title=titles
    )
    assert agree == "Claude и локальная: у двери"
    pending = say.opinions_line(
        ops({"label": "door_try"}, {"pending": True}), cloud="Claude", title=titles
    )
    assert pending == "Claude: у двери · локальная: ещё думает"
    none = say.opinions_line(
        ops({"error": "timeout"}, {"abstained": True}), cloud="Claude", title=titles
    )
    assert none == "Claude: нет ответа · локальная: не ясно"
    assert say.opinions_line([{"judge": "cloud"}], cloud="Claude", title=titles) is None
    facts = say.AlertFacts(
        camera="Улица", started_at=0.0, level_rank=0, level_title="Критично",
        description="Человек дёргает дверь", who="незнакомец", opinions=line,
    )  # fmt: skip
    text = say.alert_text(facts, now=0.0)
    assert "💬 Человек дёргает дверь\n⚖️ Claude: прохожий · локальная: у двери" in text
    assert "⚖️" not in say.alert_text(dataclasses.replace(facts, opinions=None), now=0.0)


def test_the_status_block(russian: Any) -> None:
    block = say.judges_text(
        [
            say.JudgesWindow("за сутки", clips=12, agree=9, only_cloud=1, only_local=1,
                             unpaired=1),
            say.JudgesWindow("за 7 дней", clips=0, agree=0, only_cloud=0, only_local=0,
                             unpaired=0),
        ],
        cloud="Claude", rated=5, cloud_right=4, local_right=2,
    )  # fmt: skip
    assert "за сутки: сравнено 11, согласны в 9; тревога только у Claude 1, только у " in block
    assert "без второго мнения 1" in block
    assert "за 7 дней: пока нет роликов с мнением обеих" in block
    assert "Ваши оценки (5, 7 дней): Claude прав в 4, локальная в 2" in block


# --- the record: /status and `vidette eval alerts --opinions` ----------------------------


def event_with(cloud: dict[str, Any], local: dict[str, Any], *, eid: str = "e1") -> EventRow:
    intent = {"verdicts": [{"policy": "home", "alert": True, "label": "door_try",
                            "opinions": [{"judge": "cloud", **cloud},
                                         {"judge": "local", **local}]}]}  # fmt: skip
    return EventRow(
        id=eid, camera="porch", started_at=1.0, ended_at=2.0, state="confirmed", kinds=[],
        zones=[], geometry={}, summary=None, intent=intent, policy="home", feedback=None,
        favorite=False, source="clips", source_ref=eid, upstream=None, snapshot_path=None,
        clip_path=None,
    )  # fmt: skip


A = {"alert": True, "label": "door_try", "level": "critical"}
Q = {"alert": False, "label": "passer_by", "level": "none"}


def test_pair_counts_and_whose_call_the_marks_agreed_with(tmp_path: Path) -> None:
    rows = [
        event_with(A, A, eid="both"),
        event_with(Q, Q, eid="none"),
        event_with(A, Q, eid="cloud"),
        event_with(Q, A, eid="local"),
        event_with(A, {"pending": True}, eid="waiting"),
    ]
    counts = compare.pair_counts(rows)
    assert (counts.clips, counts.agree, counts.only_cloud, counts.only_local) == (5, 2, 1, 1)
    assert counts.unpaired == 1 and counts.compared == 4
    cfg = alerts_config(tmp_path)
    split = compare.rating_split(
        cfg, rows, {"cloud": ["wrong"], "local": ["right", "right"], "both": ["right", "wrong"]}
    )
    assert (split.rated, split.cloud_right, split.local_right) == (2, 0, 2)


def test_each_way_of_deciding_is_scored() -> None:
    items: list[tuple[Any, bool | None, bool | None]] = [
        ("right", True, False), ("right", False, True), ("wrong", True, False),
        ("wrong", False, False), ("wrong", None, True), ("disputed", True, True),
    ]  # fmt: skip
    scores = {s.rule: s for s in compare.score_rules(items)}
    assert (scores["either"].right_fire, scores["either"].wrong_fire) == (2, 2)
    assert (scores["cloud"].right_fire, scores["cloud"].wrong_fire) == (1, 2)  # None → local's
    assert (scores["local"].right_fire, scores["local"].wrong_fire) == (1, 1)
    assert scores["cloud"].right == 2 and scores["cloud"].wrong == 3


def test_eval_alerts_opinions_scores_both_judges_without_a_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    database = asyncio.run(
        seeded(tmp_path, {"door": [{"answer": "right"}],
                          "walk": [{"answer": "wrong", "reason": "passing"}],
                          "cat": [{"answer": "wrong", "reason": "animal"}]})
    )  # fmt: skip

    async def add_opinions() -> None:
        db = Database(database)
        await db.connect()
        try:
            said = {"door": (A, Q), "walk": (Q, A), "cat": (Q, Q)}
            for row in await db.list_events(limit=10):
                cloud, local = said[Path(row.clip_path or row.source_ref).stem]
                intent = dict(row.intent or {})
                intent["verdicts"][0]["opinions"] = [
                    {"judge": "cloud", **cloud}, {"judge": "local", **local}
                ]
                await db.update_event(row.id, intent=intent)
        finally:
            await db.close()

    asyncio.run(add_opinions())
    cfg = alerts_config(tmp_path)
    cfg_file = tmp_path / "serve.yaml"
    cfg_file.write_text(json.dumps(cfg.model_dump(mode="json", exclude_none=True)))
    out = tmp_path / "eval"
    code = main(["eval", "alerts", "--config", str(cfg_file), "--db", str(database),
                 "--dir", str(out), "--opinions"])  # fmt: skip
    assert code == 0
    report = capsys.readouterr().out
    assert "3 of 3 rated alert(s) have both opinions" in report
    assert "either (an alert from either goes out)" in report
    cloud_row = next(line for line in report.splitlines() if "cloud decides (its no" in line)
    assert cloud_row.split()[-3:] == ["1/1", "0/2", "1.00"]
    either_row = next(line for line in report.splitlines() if "either (an alert" in line)
    assert either_row.split()[-3:] == ["1/1", "1/2", "0.50"]
    assert "the cloud judge alone was right about 3 of 3" in report
    assert "the local judge alone was right about 1 of 3" in report
    assert not (out / "replays").exists()  # nothing was replayed


def test_levels_fixture_matches_the_policy_here() -> None:
    assert list(LEVELS) == [level.name for level in POLICY.levels]
    assert isinstance(Opinion(judge="local"), Opinion)
