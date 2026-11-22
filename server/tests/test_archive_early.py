"""The archive before a folder is full (ADR-0039): what calls an early run, how runs are
spaced and never overlap, what is copied first, what goes to make room (copies only,
nothing anything keeps), and the owner told once a day when the archive fails."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from test_archive import DAY, add_clip, fake_age, make_config, serve_db  # noqa: F401
from test_telegram import OWNER, bot

from vidette.archive import manifest
from vidette.archive.engine import Archiver, RunReport, datasets, read_state
from vidette.archive.pressure import Pressure, pressures
from vidette.archive.status import status_lines
from vidette.archive.target import ArchiveError, LocalTarget
from vidette.archive.worker import ArchiveWorker, early_due
from vidette.collect.collector import (
    STATE_DIR,
    STATE_FILE,
    Collector,
    CollectSettings,
    collect_limits,
)
from vidette.collect.disk import DiskLimits
from vidette.collect.prune import PruneSettings, stored_clips
from vidette.collect.target import RtspTarget
from vidette.core.config import VidetteConfig
from vidette.telegram import i18n

GB = 1_000_000_000
H = 3600.0


@pytest.fixture(autouse=True)
def _private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDETTE_DATA", str(tmp_path / "data"))
    monkeypatch.delenv("VIDETTE_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def collector_state(dataset: Path, **data: Any) -> None:
    path = dataset / STATE_DIR / STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def limits(cap: int | None = 30 * GB, floor: int = 10 * GB, age: float = H) -> dict[str, Any]:
    return {"max_size_bytes": cap, "min_free_bytes": floor, "prune_min_age_s": age}


def pressed(config: VidetteConfig, camera: str, **values: Any) -> Pressure:
    ds = next(d for d in datasets(config) if d.camera == camera)
    defaults: dict[str, Any] = {
        "dataset": ds, "reasons": ("test",), "size_bytes": 0, "cap_bytes": None,
        "low_bytes": None, "device": 1, "free_bytes": 0, "disk_target_bytes": None,
        "min_age_s": H,
    }  # fmt: skip
    return Pressure(**(defaults | values))


def copied(config: VidetteConfig, root: Path, *ids: str, at: float) -> None:
    target = Archiver(config).target.fingerprint
    for cid in ids:
        manifest.add(root, manifest.Copied(cid, f"street/d/{cid}", 1, "h", at, target))


# --- what the collector says, what serve measures --------------------------------------------


def test_the_collector_writes_its_limits_and_serve_reads_them(tmp_path: Path) -> None:
    dataset = tmp_path / "street"
    settings = CollectSettings(
        dataset=dataset, camera="street",
        limits=DiskLimits(max_dataset_bytes=30 * GB, min_free_bytes=10 * GB),
        prune=PruneSettings(min_age_s=1800.0),
    )  # fmt: skip
    collector = Collector(RtspTarget.parse("rtsp://127.0.0.1:1/x", "street"), settings)
    collector.not_kept()
    found = collect_limits(dataset)
    assert found.max_size_bytes == 30 * GB and found.min_free_bytes == 10 * GB
    assert found.prune_min_age_s == 1800.0 and len(found.not_kept_at) == 1
    # a collector that does not prune says so; one from before the limits says no cap
    collector_state(dataset, not_kept_at=[5.0])
    old = collect_limits(dataset)
    assert old.max_size_bytes is None and old.min_free_bytes is None and old.not_kept_at == (5.0,)
    assert collect_limits(tmp_path / "nowhere").max_size_bytes is None


def test_what_calls_an_early_run(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), None)
    now = time.time()
    street, door = tmp_path / "street", tmp_path / "door"
    collector_state(street, limits=limits(30 * GB), not_kept_at=[now - 2 * H])
    collector_state(door, limits=limits(22 * GB))
    sizes = {street: int(23 * GB), door: int(17 * GB)}
    free = {street: 30 * GB, door: 30 * GB}

    def look(since: float) -> list[Pressure]:
        return pressures(config, now, since=since, measure=sizes.__getitem__,
                         free=free.__getitem__)  # fmt: skip

    assert look(now - H) == [], "23 of 30 GB and 17 of 22 GB are under 80 %"
    sizes[street] = int(24.5 * GB)
    [one] = look(now - H)
    assert one.dataset.camera == "street" and one.reasons == ("82% of its 30 GB cap",)
    assert one.low_bytes == 21 * GB and one.disk_target_bytes is None
    # a lost clip since the last run's start is a reason too; one before it is not
    [one] = look(now - 3 * H)
    assert one.reasons[1].startswith("1 clip(s) not kept since ")
    # the disk under the floor plus the margin (5 GB): every folder on it
    sizes[street] = int(20 * GB)
    free[street] = free[door] = 14 * GB
    found = look(now - H)
    assert [p.dataset.camera for p in found] == ["street", "front_door"]
    assert all(p.disk_target_bytes == 20 * GB and p.low_bytes is None for p in found)
    assert found[0].reasons == ("14 GB free on its disk, the floor is 10 GB",)
    # a collector that does not say its cap: only the disk and lost clips count
    collector_state(street, not_kept_at=[now - 60])
    free[street] = free[door] = 30 * GB
    sizes[street] = int(29.9 * GB)
    [one] = look(now - H)
    assert one.cap_bytes is None and one.low_bytes is None and "not kept" in one.reasons[0]
    off = make_config(tmp_path, str(tmp_path / "archive"), None, early={"enabled": False})
    assert not early_due(off, now, {})


def test_early_settings_are_checked() -> None:
    base = {"enabled": True, "target": "/x", "encrypt": False}
    with pytest.raises(ValueError, match="low_water must be below"):
        VidetteConfig.model_validate(
            {"archive": base | {"early": {"high_water": 0.6, "low_water": 0.7}}}
        )
    with pytest.raises(ValueError, match=r"early\.every"):
        VidetteConfig.model_validate({"archive": base | {"early": {"every": "soon"}}})
    defaults = VidetteConfig.model_validate({"archive": base}).archive.early
    assert defaults.enabled and defaults.high_water == 0.8 and defaults.low_water == 0.7


# --- spacing and the lock ----------------------------------------------------------------------


def test_early_runs_are_spaced_and_never_overlap(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), None)
    now = time.time()
    assert early_due(config, now, {})
    assert not early_due(config, now, {"started": now - 29 * 60}), "every 30m by default"
    assert early_due(config, now, {"started": now - 31 * 60})
    archiver = Archiver(config, clock=lambda: now)
    before = {"running": True, "started": now - 60, "target": "the other run"}
    (tmp_path / "archive-state.json").write_text(json.dumps(before))
    with archiver._locked():  # another run (the CLI, say) holds the lock
        assert archiver.busy()
        report = Archiver(config, clock=lambda: now).run(pressure=[pressed(config, "street")])
        assert report.busy and report.copied == 0
        assert read_state(config) == before, "the run in progress keeps its state file"
    assert not archiver.busy()


# --- what an early run copies first, and what it deletes --------------------------------------


def test_an_early_run_copies_first_what_the_pruner_takes_next(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), None, bandwidth="1MB")
    serve_db(tmp_path / "v.db")
    now = time.time()
    street, door = tmp_path / "street", tmp_path / "door"
    labelled = add_clip(street, now - 5 * H)
    door_old = add_clip(door, now - 4 * H)
    loose = add_clip(street, now - 3 * H)
    (street / "labels.yaml").write_text(
        f"version: 1\nname: t\nentries:\n  - id: {labelled}\n    scenario: x\n"
        f"    status: draft\n    media: [clips/{labelled}.mp4]\n"
    )
    archiver = Archiver(config, clock=lambda: now)
    report = RunReport(started=now)
    early = archiver._candidates(now, "2000-01-01", report, pressure=[pressed(config, "street")])
    order = [clip.id for _ds, clip in early]
    assert order == [loose, labelled, door_old], "street's loose clip first, then oldest first"
    plain = [clip.id for _ds, clip in archiver._candidates(now, "2000-01-01", report)]
    assert plain == [labelled, door_old, loose]
    # outside the window it runs all the same
    shut = make_config(tmp_path, str(tmp_path / "archive"), None, window="03:00-03:01")
    report = Archiver(shut, clock=lambda: now).run(pressure=[pressed(shut, "street")])
    assert report.copied == 3 and report.early == ["street"] and report.trigger == "street: test"


def test_making_room_takes_copies_only_oldest_first_down_to_low_water(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), None, keep_local="1d")
    serve_db(tmp_path / "v.db")
    now = time.time()
    street = tmp_path / "street"
    ancient = add_clip(street, now - 30 * H)  # older than keep_local: keep_local takes it
    old = add_clip(street, now - 6 * H)
    middle = add_clip(street, now - 5 * H)
    uncopied = add_clip(street, now - 4 * H)
    labelled = add_clip(street, now - 3 * H)
    newer = add_clip(street, now - 2 * H)
    young = add_clip(street, now - 0.5 * H)  # younger than the collector's --prune-min-age
    (street / "labels.yaml").write_text(
        f"version: 1\nname: t\nentries:\n  - id: {labelled}\n    scenario: x\n"
        f"    status: draft\n    media: [clips/{labelled}.mp4]\n"
    )
    copied(config, street, ancient, old, middle, labelled, newer, young, at=now)
    archiver = Archiver(config, clock=lambda: now)
    report = RunReport(started=now)
    archiver._local_retention(now, report)
    assert report.local_deleted == 1 and ancient not in {c.id for c in stored_clips(street)}
    # 8 kB over the low water: the two oldest copies go (about 4.5 kB each), no more
    p = pressed(config, "street", cap_bytes=200_000, low_bytes=92_000, size_bytes=100_000)
    archiver.make_room([p], now, report, measure=lambda _path: 100_000)
    left = {clip.id for clip in stored_clips(street)}
    assert {old, middle}.isdisjoint(left) and report.made_room == 2, report
    assert {uncopied, labelled, newer, young} <= left
    # however much is asked for: never a clip without a copy, one that is kept, or a young one
    huge = pressed(config, "street", cap_bytes=200_000, low_bytes=0)
    archiver.make_room([huge], now, report, measure=lambda _path: 10**12)
    assert {clip.id for clip in stored_clips(street)} == {uncopied, labelled, young}
    assert report.made_room == 3 and report.made_room_bytes > 0
    assert not (street / "frames" / newer).exists(), "a clip goes with its key frames"
    # keep_local: forever keeps the copies here: only a low disk would make room
    forever = make_config(tmp_path, str(tmp_path / "archive"), None, keep_local="forever")
    again = add_clip(street, now - 2.5 * H)
    copied(forever, street, again, at=now)
    kept = RunReport(started=now)
    Archiver(forever, clock=lambda: now).make_room([huge], now, kept, measure=lambda _p: 10**12)
    assert kept.made_room == 0 and again in {clip.id for clip in stored_clips(street)}


def test_the_disk_is_relieved_across_folders_oldest_first_also_on_vacation(
    tmp_path: Path,
) -> None:
    from vidette.vacation import set_vacation, vacation_path

    config = make_config(tmp_path, str(tmp_path / "archive"), None)
    serve_db(tmp_path / "v.db")
    now = time.time()
    street, door = tmp_path / "street", tmp_path / "door"
    s1, s2 = add_clip(street, now - 6 * H), add_clip(street, now - 3 * H)
    d1 = add_clip(door, now - 5 * H)
    copied(config, street, s1, s2, at=now)
    copied(config, door, d1, at=now)
    set_vacation(vacation_path(config.storage.database), True, by="test", now=now)
    archiver = Archiver(config, clock=lambda: now)
    report = RunReport(started=now, vacation=True)
    disk = {"free": 0}

    def free(_path: Path) -> int:
        return disk["free"]

    folder_full = pressed(config, "street", cap_bytes=10**6, low_bytes=0)
    archiver.make_room([folder_full], now, report, measure=lambda _p: 10**6, free=free)
    assert report.made_room == 0, "on vacation a full folder is left to its own pruner"
    # the disk wants 8 kB: the two oldest clips across both folders (about 4.5 kB each)
    need = [pressed(config, cam, disk_target_bytes=8000) for cam in ("street", "front_door")]
    archiver.make_room(need, now, report, measure=lambda _p: 0, free=free)
    assert report.made_room == 2
    assert {c.id for c in stored_clips(street)} == {s2} and not stored_clips(door)


def test_an_early_run_end_to_end(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), None, keep_local="1d")
    serve_db(tmp_path / "v.db")
    now = time.time()
    street = tmp_path / "street"
    clips = [add_clip(street, now - (6 - n) * H) for n in range(4)]  # 6 h … 3 h old
    collector_state(street, limits=limits(cap=100_000, floor=1, age=H))
    size = sum(f.stat().st_size for f in street.rglob("*") if f.is_file())
    collector_state(street, limits=limits(cap=int(size / 0.85), floor=1, age=H))
    [p] = pressures(config, now, since=0.0, free=lambda _path: 10**15)
    assert p.reasons[0].startswith("85% of its ") and p.reasons[0].endswith(" cap"), p
    report = Archiver(config, clock=lambda: now).run(pressure=[p])
    assert report.error is None and report.copied == 4 and report.made_room >= 1, report
    left = {c.id for c in stored_clips(street)}
    assert clips[0] not in left and clips[-1] in left, "the oldest copies went first"
    assert "early (street: " in report.line() and "room made: " in report.line()


# --- the worker: when it runs, and the owner told once a day ---------------------------------


class Unreachable(LocalTarget):
    def days(self) -> Any:
        raise ArchiveError("ssh: connect to host work-pc port 22: Operation timed out")


async def test_the_worker_runs_early_and_tells_the_owner_once_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), None, window="03:00-03:01")
    serve_db(tmp_path / "v.db")
    clock = [datetime(2026, 11, 22, 14, 0).timestamp()]
    told: list[str] = []
    events: list[str] = []

    async def tell(text: str) -> None:
        told.append(text)

    async def emit(kind: str, _payload: dict[str, Any]) -> None:
        events.append(kind)

    calls: list[int] = []

    def measure() -> list[Pressure]:
        calls.append(1)
        return [pressed(config, "street", reasons=("85% of its 30 GB cap",))]

    worker = ArchiveWorker(config, emit=emit, tell=tell, clock=lambda: clock[0], measure=measure)
    monkeypatch.setattr(
        "vidette.archive.worker.Archiver",
        lambda *a, **k: Archiver(*a, **k, target=Unreachable(tmp_path / "archive")),
    )
    report = await worker.tick()
    assert report is not None and report.error is not None and report.early == ["street"]
    assert events == ["archive.failed"] and len(told) == 1 and "timed out" in told[0]
    assert await worker.tick() is None, "the next look is within archive.early.every"
    clock[0] += 31 * 60
    await worker.tick()
    assert events == ["archive.failed"] * 2 and len(told) == 1, "told once a day"
    clock[0] += DAY
    await worker.tick()
    assert len(told) == 2, "the next day, once more"
    # nothing to relieve: no run at all
    clock[0] += DAY
    worker._measure = lambda: []
    assert await worker.tick() is None


async def test_the_bot_says_it_once_without_a_sound_in_the_alerts_topic(tmp_path: Path) -> None:
    b = await bot(tmp_path, topics=f"{OWNER}:alerts=7,digest=8")
    try:
        await b.service.archive_failing("ssh: connect to host <work> port 22: timed out")
        [sent] = b.fake.all("sendMessage")
        params = sent.params
        assert params["chat_id"] == OWNER and params["message_thread_id"] == 7
        assert params["disable_notification"] is True
        assert params["text"].startswith("⚠️ Архив: ролики не копируются (ssh: connect")
        assert "&lt;work&gt;" in params["text"]
    finally:
        await b.service.api.aclose()
        await b.db.close()


def test_status_says_an_early_run_and_what_it_freed(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), None)
    now = time.time()
    last = {"started": now - 120, "ended": now - 60, "copied": 3, "copied_bytes": 3 * GB,
            "early": ["street"], "made_room_bytes": 2 * GB, "local_freed": 0}  # fmt: skip
    (tmp_path / "archive-state.json").write_text(
        json.dumps({"running": False, "started": now - 120, "last": last})
    )
    i18n.use("ru")
    try:
        line = status_lines(config, now)[0]
        assert "(досрочно: street)" in line and "здесь освобождено 2 GB" in line, line
    finally:
        i18n.use("en")
