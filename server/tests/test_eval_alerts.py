"""`vidette eval alerts`: the rated alerts become a set, are replayed through the worker
with today's config, and the report counts which would still go out."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from test_clipfolder import collected_clip

from vidette.__main__ import main
from vidette.clipfolder import clip_incident
from vidette.core.config import ClipFolderConfig, VidetteConfig
from vidette.core.events import InProcessEventBus
from vidette.db import Database, read_events
from vidette.eval.alerts import (
    RatedAlert,
    Replayed,
    Replayer,
    build_set,
    read_set,
    render,
    replay_all,
    score,
    write_set,
)
from vidette.events.intake import EventIntake
from vidette.verdicts.base import Case, PolicyText, Verdict

LEVELS = {
    "critical": {"wake": "always", "scenarios": {"door_try": "someone tries the door"}},
    "elevated": {"wake": "unless_known", "scenarios": {"at_house": "someone at the door"}},
    "none": {"wake": "never", "scenarios": {"passer_by": "someone walks past"}},
}


def config(tmp_path: Path, **extra: Any) -> VidetteConfig:
    data: dict[str, Any] = {
        "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
        "clip_folders": [{"path": str(tmp_path / "porch"), "camera": "porch"}],
        "policies": [{"name": "home", "description": "a house", "levels": LEVELS}],
    }
    data.update(extra)
    return VidetteConfig.model_validate(data)


async def seeded(tmp_path: Path, answers: dict[str, list[dict[str, Any]]]) -> Path:
    """A service database with one clip-folder event per key of `answers`, each sent as an
    alert to two chats with the given answers (None: no answer)."""
    cfg = config(tmp_path)
    db = Database(cfg.storage.database)
    await db.connect()
    intake = EventIntake(db, InProcessEventBus(), media_dir=cfg.storage.media_dir)
    folder = ClipFolderConfig(path=tmp_path / "porch", camera="porch")
    for clip_id, said in answers.items():
        clip = collected_clip(tmp_path / "porch", clip_id, camera="porch")
        incident = clip_incident(folder, clip)
        await intake.handle("incident.closed", incident.model_dump(mode="json"))
        row = await db.get_event_by_source(incident.source, incident.source_id)
        assert row is not None
        intent = {"verdicts": [{"policy": "home", "label": "at_house", "level": "elevated",
                                "alert": True, "confidence": 0.9}]}  # fmt: skip
        await db.update_event(row.id, intent=intent, state="confirmed", policy="home")
        for chat, data in enumerate(said, start=100):
            await db.insert_telegram_message(
                chat, "alert", event_id=row.id, camera="porch", level="elevated", data=data
            )
    await db.insert_telegram_message(1, "test", data={"answer": "right"})
    await db.close()
    return cfg.storage.database


async def test_the_set_merges_answers_and_keeps_no_chat(tmp_path: Path) -> None:
    database = await seeded(
        tmp_path,
        {
            "a-right": [{"answer": "right"}, {}],
            "b-wrong": [{"answer": "wrong", "reason": "animal"},
                        {"answer": "wrong", "reason": "light"}],
            "c-disputed": [{"answer": "right"}, {"answer": "wrong", "reason": "ours"}],
            "d-unsure": [{"answer": "unsure"}],
            "e-none": [{}],
        },
    )  # fmt: skip
    alerts = build_set(database)
    by_clip = {Path(a.clip or "").stem: a for a in alerts}
    assert sorted(by_clip) == ["a-right", "b-wrong", "c-disputed"]
    assert by_clip["a-right"].truth == "right" and by_clip["a-right"].answers == 1
    assert by_clip["b-wrong"].reasons == ("animal", "light")
    assert by_clip["c-disputed"].truth == "disputed"
    assert by_clip["b-wrong"].level == "elevated" and by_clip["b-wrong"].label == "at_house"
    path = write_set(alerts, tmp_path / "out")
    assert "100" not in path.read_text() and "chat" not in path.read_text()
    assert read_set(tmp_path / "out") == alerts


@dataclass
class ScriptedJudge:
    verdicts: dict[str, Verdict]  # clip stem → verdict
    seen: list[str] = field(default_factory=list)
    name: str = "scripted"
    description: str = "scripted"

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        stem = case.media[0].stem
        self.seen.append(stem)
        return self.verdicts[stem]


def _verdict(label: str, level: str, *, alert: bool = True, persons: int = 1) -> Verdict:
    return Verdict(alert=alert, label=label, level=level, confidence=0.9, persons=persons,
                   rationale=label)  # fmt: skip


async def test_replay_runs_the_worker_and_the_routing(tmp_path: Path) -> None:
    database = await seeded(
        tmp_path,
        {
            "door": [{"answer": "right"}],
            "walk": [{"answer": "wrong", "reason": "passing"}],
            "stays": [{"answer": "wrong", "reason": "ours"}],
        },
    )
    cfg = config(tmp_path)
    judge = ScriptedJudge(
        {
            "door": _verdict("door_try", "critical"),
            "walk": _verdict("passer_by", "none", alert=False),
            "stays": _verdict("at_house", "elevated"),
        }
    )
    replayer = Replayer(
        cfg, judges=lambda _b: judge, work_dir=tmp_path / "work", history=read_events(database)
    )
    alerts = build_set(database)
    results = await replay_all(alerts, replayer.replay, tmp_path / "cache", say=lambda _l: None)
    by_clip = {Path(a.clip or "").stem: r for a, r in zip(alerts, results, strict=True)}
    assert by_clip["door"].fires and by_clip["door"].route == "alert"
    assert not by_clip["walk"].fires and by_clip["walk"].state == "dismissed"
    assert by_clip["stays"].fires  # elevated, nobody recognized: wakes
    assert by_clip["door"].verdict is not None and by_clip["door"].verdict["label"] == "door_try"
    found = score(alerts, results)
    assert (found.right_fire, found.right, found.wrong_fire, found.wrong) == (1, 1, 1, 2)
    assert found.by_reason == {"passing": (0, 1), "ours": (1, 1)}
    assert found.precision == 0.5 and found.recall == 1.0
    # the live database is untouched: its events are still the alerts they were
    assert all(r.state == "confirmed" for r in read_events(database))
    # cached: a second run asks the judge nothing
    before = len(judge.seen)
    again = await replay_all(alerts, replayer.replay, tmp_path / "cache", say=lambda _l: None)
    assert len(judge.seen) == before and [r.fires for r in again] == [r.fires for r in results]


def test_report_names_a_lost_right_alert() -> None:
    alerts = [
        RatedAlert("e1", "porch", 1.8e9, "c1.mp4", "right"),
        RatedAlert("e2", "porch", 1.8e9, "c2.mp4", "wrong", reasons=("animal",)),
    ]
    results = [Replayed("e1", False, "dismissed"), Replayed("e2", False, "dismissed")]
    text = render(alerts, results, fingerprint="abc", judge="stub")
    assert "RIGHT alerts that would NOT fire" in text and "e1" in text
    assert "animal         0/1" in text
    assert score(alerts, results).recall == 0.0


async def test_a_failing_replay_is_reported_not_cached(tmp_path: Path) -> None:
    alerts = [RatedAlert("e1", "porch", 1.8e9, "c1.mp4", "right")]

    async def broken(alert: RatedAlert) -> Replayed:
        raise RuntimeError("model server gone")

    results = await replay_all(alerts, broken, tmp_path / "cache", say=lambda _l: None)
    assert results[0].state == "missing" and "model server gone" in (results[0].note or "")
    assert not list((tmp_path / "cache").glob("*.json"))


def test_cli_with_the_stub_judge(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    database = asyncio.run(seeded(tmp_path, {"door": [{"answer": "right"}]}))
    cfg_file = tmp_path / "serve.yaml"
    cfg_file.write_text(
        json.dumps(config(tmp_path).model_dump(mode="json", exclude_none=True)), encoding="utf-8"
    )
    out = tmp_path / "eval"
    code = main(["eval", "alerts", "--config", str(cfg_file), "--db", str(database),
                 "--dir", str(out), "--judge", "stub"])  # fmt: skip
    assert code == 0
    text = capsys.readouterr().out
    assert "rated alerts: 1 events (1 right, 0 wrong, 0 disputed)" in text
    assert "RIGHT alerts that would NOT fire" in text  # the stub never alerts
    assert (out / "set.json").is_file()
    code = main(["eval", "alerts", "--config", str(cfg_file), "--db", str(database),
                 "--dir", str(out), "--judge", "stub",
                 "--set", "understanding.windows.enabled=false"])  # fmt: skip
    assert code == 0
    assert len(list((out / "replays").iterdir())) == 2  # another pipeline, another cache
