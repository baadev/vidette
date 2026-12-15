"""The presence watch (ADR-0051): a person who stands still is looked for at the place
they stopped, kept on video by the collector and judged as a stay.

The case of 15.12 is replayed from numbers only: the pre-filter's two sightings of the
man walking in (clip 20261215-222625 of the street camera) and what the presence watch's
own crop and detector found on frames of that clip and the next one (22:28:02, someone
else walking past him), measured once with YOLOX-S. No footage is in the repository."""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fakes.rtsp_camera import FakeRtspCamera, encode_street_stream
from test_clipfolder import collected_clip
from test_collect_continuous import continuous_for, run_until, settings_for
from test_triage import CountingJudge, ScriptedTriager, _emit, make_clip

import vidette.presence.service as service_module
from vidette.clipfolder import clip_incident
from vidette.collect.clips import ClipMeta
from vidette.collect.continuous import ContinuousCollector
from vidette.collect.target import RtspTarget
from vidette.core.config import ClipFolderConfig, VidetteConfig, VlmBackend
from vidette.core.events import InProcessEventBus
from vidette.core.incidents import Incident
from vidette.db import Database
from vidette.events.intake import EventIntake
from vidette.linked import has_person
from vidette.presence.keep import (
    LINGER_S,
    PRESENCE_STRETCH,
    KeepWatch,
    PresenceKeep,
    read_keeps,
    write_keep,
)
from vidette.presence.ring import RingFrame
from vidette.presence.service import PresenceJudging, PresenceService, judge_line
from vidette.presence.watch import (
    Box,
    Watch,
    WatchSettings,
    best_match,
    same_place,
    search_crop,
    to_picture,
)
from vidette.telegram.i18n import t
from vidette.telegram.text import presence_line
from vidette.triage.detector import Detection
from vidette.triage.observe import Observation, SeenFrame
from vidette.triage.rules import Decision, Facts, TriageClass
from vidette.triage.track import Sighting
from vidette.verdicts.base import Case
from vidette.verdicts.worker import VerdictWorker

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
SETTINGS = WatchSettings()
STREET = (2160, 3840)  # the street camera's upright picture (4K turned 270°)

# --- 15.12, the street camera ------------------------------------------------------------
CLIP_START = datetime(2026, 12, 15, 22, 26, 25, 430000).timestamp()
CLIP_END = datetime(2026, 12, 15, 22, 26, 37, 459000).timestamp()
# the pre-filter's sightings of him walking in: (seconds into the clip, score, box)
WALKING_IN = [Sighting(5.67, 0.233, (0.1208, 0.2668, 0.1654, 0.1348)),
              Sighting(6.24, 0.619, (0.138, 0.224, 0.127, 0.152))]  # fmt: skip
# what the watch's square around the place gave, frame by frame (clock time, score, box)
STANDING = [
    ("22:26:35.43", 0.729, (0.0385, 0.2112, 0.0902, 0.1061)),
    ("22:26:36.43", 0.740, (0.0405, 0.2147, 0.0868, 0.1015)),
    ("22:26:37.23", 0.399, (0.0044, 0.2266, 0.1228, 0.0921)),
    ("22:28:03.24", 0.786, (0.0012, 0.2209, 0.1248, 0.0951)),
    ("22:28:05.74", 0.854, (0.0018, 0.2206, 0.1237, 0.0977)),
    ("22:28:09.74", 0.787, (0.0045, 0.2236, 0.1207, 0.0941)),
    ("22:28:15.74", 0.854, (0.0019, 0.2212, 0.1231, 0.0973)),
]
# the man walking past him at 22:28:03 (the second clip's reason), on the whole picture
PASSER_BY = (0.665, 0.238, 0.071, 0.161)


def clock(text: str) -> float:
    hms, _, frac = text.partition(".")
    at = datetime.strptime(f"2026-12-15 {hms}", "%Y-%m-%d %H:%M:%S")
    return at.timestamp() + float(f"0.{frac or 0}")


def tonight_watch() -> Watch:
    return Watch(
        camera="street", anchor=WALKING_IN[-1].box,
        first_seen=CLIP_START + WALKING_IN[0].t, last_seen=CLIP_START + WALKING_IN[-1].t,
        started=clock("22:26:35"), since=CLIP_END, rotation=270, size=STREET,
    )  # fmt: skip


# --- one place ---------------------------------------------------------------------------


def test_one_place_is_close_for_the_boxes_size_and_alike_in_size() -> None:
    walking_in = WALKING_IN[-1].box
    at_the_fence = STANDING[0][2]
    assert same_place(walking_in, at_the_fence), "he stopped a step from where he was last seen"
    assert same_place(at_the_fence, STANDING[3][2])
    assert not same_place(at_the_fence, PASSER_BY), "someone across the street is elsewhere"
    x, y, w, h = at_the_fence
    assert not same_place(at_the_fence, (x, y - h, w * 2.5, h * 2.5)), "much nearer the camera"
    assert not same_place(at_the_fence, (x, y + 0.9 * h, w, h)), "below: another person"


def test_the_detector_looks_at_a_square_around_the_place_inside_the_picture() -> None:
    crop = search_crop(WALKING_IN[-1].box, *STREET)
    assert crop == (0.0, 0.072, 0.8107, 0.456)
    _left, _top, width, height = crop
    assert width * STREET[0] == pytest.approx(height * STREET[1], rel=1e-3), "square in pixels"
    tiny = search_crop((0.5, 0.5, 0.001, 0.001), *STREET)
    assert tiny[2] * STREET[0] == pytest.approx(0.2 * 2160, rel=1e-3), "at least a fifth"
    corner = search_crop((0.95, 0.95, 0.05, 0.05), *STREET)
    assert corner[0] + corner[2] <= 1.0 and corner[1] + corner[3] <= 1.0
    assert to_picture((0.1, 0.2, 0.5, 0.25), (0.5, 0.5, 0.2, 0.4)) == (0.35, 0.325, 0.1, 0.1)


def test_the_match_is_the_nearest_person_at_the_place_never_a_shape_already_there() -> None:
    anchor = STANDING[0][2]
    near = (0.045, 0.215, 0.09, 0.1)
    farther = (0.11, 0.25, 0.09, 0.1)
    people = [(0.8, farther), (0.6, near), (0.9, PASSER_BY)]
    assert best_match(anchor, people, min_score=0.35) == near
    assert best_match(anchor, [(0.3, near)], min_score=0.35) is None, "too unsure"
    assert best_match(anchor, people, min_score=0.35, already=[near, farther]) is None


# --- a watch: start, stop, the limit -------------------------------------------------------


def test_tonights_man_is_one_stay_and_the_passer_by_is_not_part_of_it() -> None:
    watch = tonight_watch()
    for text, score, box in STANDING:
        people: list[tuple[float, Box]] = [(score, box)]
        if text.startswith("22:28:03"):
            people.append((0.81, PASSER_BY))  # someone walks past him: not him
        assert watch.look(clock(text), people, SETTINGS) == "seen"
    assert watch.established and watch.seen == len(STANDING)
    assert watch.anchor == STANDING[-1][2], "the place follows him"
    assert watch.stay == "street-20261215-222631"
    assert watch.stay_s == pytest.approx(clock("22:28:15.74") - (CLIP_START + 5.67), abs=0.01)
    assert watch.stay_s > 100
    # the first kept clip (22:26:37 to 22:27:37) is the one judged: he stood about a minute
    first = (CLIP_END, CLIP_END + 60)
    assert watch.wants_judge(*first, SETTINGS)
    watch.judged.append(first[1])
    assert watch.minutes(first[1]) == pytest.approx(66.4 / 60, abs=0.02)
    assert not watch.wants_judge(first[1], first[1] + 60, SETTINGS), "not again so soon"
    # he leaves: three looks without him end the stay
    gone = clock("22:28:30")
    for n in range(3):
        outcome = watch.look(gone + 15 * n, [(0.81, PASSER_BY)], SETTINGS)
    assert outcome == "ended" and watch.ended == "left"
    assert watch.keep_until(gone + 60, SETTINGS) == pytest.approx(clock("22:28:15.74") + 15)
    late = watch.last_seen + 3 * 15
    assert not watch.wants_judge(late, late + 60, SETTINGS), "a clip after he left"


def test_passers_by_never_chain_into_a_stay() -> None:
    """Someone walks past (the trigger), then other people pass elsewhere: no stay."""
    watch = Watch(camera="street", anchor=PASSER_BY, first_seen=100.0, last_seen=104.0,
                  started=120.0, since=108.0, size=STREET)  # fmt: skip
    elsewhere = [(0.9, (0.1, 0.7, 0.1, 0.2)), (0.8, (0.4, 0.5, 0.12, 0.2))]
    outcomes = [watch.look(120.0 + 15 * n, elsewhere, SETTINGS) for n in range(3)]
    assert outcomes == ["empty", "empty", "ended"] and watch.ended == "left"
    assert not watch.established and not watch.wants_judge(108.0, 168.0, SETTINGS)


def test_one_empty_look_does_not_end_a_stay_and_no_picture_is_said() -> None:
    watch = tonight_watch()
    box = STANDING[0][2]
    assert watch.look(1000.0, [(0.8, box)], SETTINGS) == "seen"
    assert watch.look(1015.0, [], SETTINGS) == "empty"
    assert watch.look(1030.0, [(0.8, box)], SETTINGS) == "seen" and watch.empties == 0
    for n in range(3):
        watch.look(1045.0 + 15 * n, None, SETTINGS)
    assert watch.ended == "no_picture"


def test_a_watch_never_runs_longer_than_its_limit() -> None:
    settings = WatchSettings(max_watch_s=120.0)
    watch = tonight_watch()
    box = STANDING[0][2]
    outcomes = [watch.look(watch.started + 15 * n, [(0.8, box)], settings) for n in range(9)]
    assert outcomes[-1] == "ended" and outcomes[:-1] == ["seen"] * 8
    assert watch.ended == "limit" and watch.ended_at == watch.started + 120
    assert watch.keep_until(watch.started + 500, settings) == watch.started + 120
    assert watch.look(watch.started + 135, [(0.8, box)], settings) == "ended"


def test_a_stay_is_judged_again_only_every_few_minutes() -> None:
    settings = WatchSettings(rejudge_every_s=300.0)
    watch = tonight_watch()
    watch.look(clock("22:26:35.43"), [(0.8, STANDING[0][2])], settings)
    assert not watch.wants_judge(CLIP_END, CLIP_END + 2, settings), "not a minute yet"
    t0 = watch.first_seen
    for n in range(1, 40):  # he stands ten minutes, a look every 15 s
        watch.look(t0 + 15 * n, [(0.8, watch.anchor)], settings)
    judged = []
    for start in range(int(CLIP_END), int(CLIP_END) + 600, 60):
        if watch.wants_judge(start, start + 60, settings):
            watch.judged.append(start + 60)
            judged.append(start + 60)
    assert len(judged) == 2 and judged[1] - judged[0] >= 300


def test_the_lease_runs_ahead_while_watching() -> None:
    watch = tonight_watch()
    assert watch.keep_until(1000.0, SETTINGS) == 1000.0 + 2 * 15 + 5
    watch.end("stopped", 990.0)
    assert watch.keep_until(1000.0, SETTINGS) == 990.0


# --- the file the collector reads --------------------------------------------------------


def test_the_presence_file_keeps_each_cameras_entry(tmp_path: Path) -> None:
    path = tmp_path / "presence.json"
    write_keep(path, PresenceKeep("street", "s1", 100.0, 200.0, 60.0), now=150.0)
    write_keep(path, PresenceKeep("front_door", "d1", 110.0, 210.0, 30.0), now=150.0)
    write_keep(path, PresenceKeep("street", "s1", 100.0, 260.0, 60.0), now=200.0)
    keeps = read_keeps(path)
    assert keeps["street"].until == 260.0 and keeps["front_door"].chunk_s == 30.0
    write_keep(path, PresenceKeep("street", "s2", 9000.0, 9100.0), now=9000.0)
    assert set(read_keeps(path)) == {"street"}, "an entry over an hour old is dropped"
    assert path.stat().st_mode & 0o777 == 0o600
    path.write_text("{not json")
    assert read_keeps(path) == {}


def test_the_collector_sees_its_camera_until_a_while_after_the_end(tmp_path: Path) -> None:
    path = tmp_path / "presence.json"
    now = [1000.0]
    watch = KeepWatch(path, "street", clock=lambda: now[0])
    assert watch.current() is None, "no file, nothing more is kept"
    write_keep(path, PresenceKeep("street", "s1", 900.0, 1010.0), now=now[0])
    other = KeepWatch(path, "yard", clock=lambda: now[0])
    assert other.current() is None
    watch._checked = float("-inf")
    keep = watch.current()
    assert keep is not None and keep.active(now[0])
    now[0] = 1010.0 + LINGER_S - 1
    assert watch.current() is not None, "the collector keeps the rest up to `until`"
    now[0] = 1010.0 + LINGER_S + 1
    assert watch.current() is None
    assert KeepWatch(None, "street").current() is None


def _collector(tmp_path: Path, keep: PresenceKeep | None) -> ContinuousCollector:
    path = tmp_path / "presence.json"
    if keep is not None:
        write_keep(path, keep, now=keep.since)
    return ContinuousCollector(
        RtspTarget.parse("rtsp://127.0.0.1:9/live0", "t"),
        settings_for(tmp_path / "street", presence_file=path),
        continuous_for(),
    )


def test_the_collector_keeps_whole_chunks_while_the_stay_lasts_then_the_rest(
    tmp_path: Path,
) -> None:
    now = time.time()
    keep = PresenceKeep("street", "street-1", now - 200.0, now + 600.0, 60.0)
    collector = _collector(tmp_path, keep)
    collector._session_first, collector._session_last = now - 300.0, now - 50.0
    collector._session_windows = [(now - 140.0, now - 125.0)]  # a passer-by's motion clip
    collector._keep_presence(final=False)
    spans = [(round(p.start - now), round(p.end - now), p.reason) for p in collector._pending]
    assert spans == [(-200, -140, PRESENCE_STRETCH), (-125, -80, PRESENCE_STRETCH)], (
        "whole 60 s pieces from `since`, without the motion clip"
    )
    assert collector.counters.presence == 2
    collector._keep_presence(final=False)
    assert len(collector._pending) == 2, "each stretch once"
    collector._session_last = now + 100.0
    write_keep(tmp_path / "presence.json", PresenceKeep("street", "street-1", keep.since,
               now - 10.0, 60.0), now=now)  # fmt: skip
    collector._presence._checked = float("-inf")
    collector._keep_presence(final=False)
    assert [round(p.end - now) for p in collector._pending][-1] == -10, "the rest, up to until"
    assert all(p.trigger == "wake" and p.min_s == 1.0 for p in collector._pending)


def test_a_stretch_already_kept_for_an_incident_is_not_kept_twice(tmp_path: Path) -> None:
    now = time.time()
    collector = _collector(tmp_path, PresenceKeep("street", "s", now - 120.0, now + 600.0, 60.0))
    collector._session_first, collector._session_last = now - 300.0, now
    collector._session_windows = [(now - 120.0, now - 60.0)]  # incident mode kept this
    collector._keep_presence(final=False)
    assert [(round(p.start - now), round(p.end - now)) for p in collector._pending] == [(-60, 0)], (
        "only what incident mode did not keep"
    )
    assert (
        collector._presence_cursor is not None and round(collector._presence_cursor[1] - now) == 0
    )


def test_no_presence_file_or_another_camera_keeps_nothing(tmp_path: Path) -> None:
    now = time.time()
    for keep in (None, PresenceKeep("yard", "y", now - 100.0, now + 100.0)):
        collector = _collector(tmp_path / (keep.camera if keep else "none"), keep)
        collector._session_first, collector._session_last = now - 300.0, now
        collector._keep_presence(final=True)
        assert collector._pending == []


@pytest.fixture(scope="module")
def still(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    return encode_street_stream(tmp_path_factory.mktemp("still") / "s.h264", motion=(90.0, 91.0))


@needs_ffmpeg
async def test_a_continuous_camera_keeps_the_stay_as_clips(tmp_path: Path, still: Path) -> None:
    """Nothing moves (a person standing still), so the gate cuts nothing; the presence
    file makes the collector keep the stream anyway, as presence stretches."""
    camera = FakeRtspCamera(still)
    await camera.reserve_port()
    await camera.wake(120)
    flag = tmp_path / "presence.json"
    write_keep(flag, PresenceKeep("street", "street-x", time.time() - 2, time.time() + 600, 5.0))
    dataset = tmp_path / "street"
    collector = ContinuousCollector(
        RtspTarget.parse(camera.url(), "t"),
        settings_for(dataset, presence_file=flag),
        continuous_for(),
    )
    await run_until(collector, asyncio.Event(), lambda: collector.stats.clips >= 1, timeout=40)
    await camera.sleep()
    metas = [
        ClipMeta.model_validate(json.loads(p.read_text()))
        for p in sorted((dataset / "clips").glob("*.json"))
    ]
    assert metas and all(m.stop_reason.startswith(PRESENCE_STRETCH) for m in metas)
    assert metas[0].trigger == "wake" and metas[0].duration_s >= 3.0
    folder = ClipFolderConfig(path=dataset, camera="street")
    incident = clip_incident(folder, dataset / metas[0].clip)
    assert incident.presence and not incident.stretch


# --- serve: the watch over the ring --------------------------------------------------------


def presence_config(tmp_path: Path, **presence: Any) -> VidetteConfig:
    return VidetteConfig.model_validate(
        {
            "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
            "clip_folders": [{"path": str(tmp_path / "street"), "camera": "street"},
                             {"path": str(tmp_path / "yard"), "camera": "yard"}],
            "understanding": {"triage": {"enabled": True}},
            "presence": {"cameras": {"street": {"ring": str(tmp_path / "ring")}}, **presence},
            "policies": [{"name": "home", "description": "the house"}],
        }
    )  # fmt: skip


def test_the_config_names_clip_folder_cameras_and_needs_the_pre_filter(tmp_path: Path) -> None:
    config = presence_config(tmp_path)
    assert config.presence.seconds("every") == 15.0 and config.presence.empty_looks == 3
    assert VidetteConfig().presence.cameras == {}, "off by default"
    base: dict[str, Any] = {
        "clip_folders": [{"path": str(tmp_path), "camera": "street"}],
        "understanding": {"triage": {"enabled": True}},
    }
    with pytest.raises(ValueError, match="no clip folder"):
        VidetteConfig.model_validate({**base, "presence": {"cameras": {"porch": {}}}})
    with pytest.raises(ValueError, match="pre-filter"):
        VidetteConfig.model_validate(
            {**base, "understanding": {}, "presence": {"cameras": {"street": {}}}}
        )
    with pytest.raises(ValueError, match="every"):
        VidetteConfig.model_validate({**base, "presence": {"every": "2s"}})


@dataclass
class PlaceDetector:
    """Returns, per look, the people given for it (boxes of the whole picture), as the
    detector would see them in the crop it is shown."""

    looks: list[list[tuple[float, Box]]]
    crops: list[Box] = field(default_factory=list)
    name: str = "place"

    def detect(self, image: bytes) -> list[Detection]:
        crop = self.crops.pop(0)
        people = self.looks.pop(0) if self.looks else []
        x, y, w, h = crop
        return [
            Detection("person", "person", score,
                      ((b[0] - x) / w, (b[1] - y) / h, b[2] / w, b[3] / h))
            for score, b in people
        ]  # fmt: skip


class FakeRing:
    """The ring as the service reads it: every frame asked for is `now`; the crop each
    look used is handed to the detector."""

    def __init__(self, detector: PlaceDetector, clock: list[float], tmp: Path) -> None:
        self.detector = detector
        self.clock = clock
        self.tmp = tmp
        self.asked: list[tuple[str, float | None, int]] = []

    async def latest(self, rings: Any, out: Path, *, now: float, rotation: int = 0,
                     crop: Any = None, max_side: int = 640) -> RingFrame:  # fmt: skip
        return self._frame("latest", None, out, rotation, crop)

    async def at(self, rings: Any, at: float, out: Path, *, rotation: int = 0, crop: Any = None,
                 max_side: int = 640) -> RingFrame:  # fmt: skip
        return self._frame("before", at, out, rotation, crop)

    def _frame(self, kind: str, at: float | None, out: Path, rotation: int, crop: Any) -> RingFrame:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"jpeg")
        self.asked.append((kind, at, rotation))
        self.detector.crops.append(crop)
        return RingFrame(out, at if at is not None else self.clock[0])


def a_clip(tmp_path: Path, started: float, length: float) -> Incident:
    when = datetime.fromtimestamp(started).astimezone()
    clip = collected_clip(tmp_path / "street", when.strftime("%Y%m%d-%H%M%S"), camera="street",
                          started=when)  # fmt: skip
    sidecar = json.loads(clip.with_suffix(".json").read_text())
    sidecar.update(
        {
            "width": 3840,
            "height": 2160,
            "rotation": 270,
            "ended_at": datetime.fromtimestamp(started + length).astimezone().isoformat(),
        }
    )
    clip.with_suffix(".json").write_text(json.dumps(sidecar))
    return Incident(source="clip-folder", source_id=str(clip), camera="street",
                    started_at=started, ended_at=started + length, media=[str(clip)])  # fmt: skip


async def run_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, looks: list[list[tuple[float, Box]]],
    *, before: list[tuple[float, Box]] | None = None, **presence: Any,
) -> tuple[PresenceService, FakeRing, list[float], Incident]:  # fmt: skip
    """A clip with a person at 15.12's sightings, then the looks given, a look every 15 s
    of a fake clock, until the watch ends."""
    now = [time.time()]
    detector = PlaceDetector([before or [], *looks])
    ring = FakeRing(detector, now, tmp_path)
    monkeypatch.setattr(service_module, "latest_frame", ring.latest)
    monkeypatch.setattr(service_module, "frame_at", ring.at)

    async def sleep(seconds: float) -> None:
        now[0] += seconds
        await asyncio.sleep(0)

    config = presence_config(tmp_path, **presence)
    service = PresenceService(config, detector, clock=lambda: now[0], sleep=sleep)
    service.start()
    incident = a_clip(tmp_path, now[0] - 32.0, 12.0)
    assert service.watches("street") and not service.watches("yard")
    assert service.problems() and "presence.cameras.street: no ring at" in service.problems()[0]
    assert service.seen(incident, WALKING_IN)
    for _ in range(500):
        state = service._cameras["street"]
        if state.task is None:
            break
        await asyncio.sleep(0)
    return service, ring, now, incident


async def test_serve_watches_the_place_keeps_the_stay_and_judges_one_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = [(0.8, STANDING[0][2])]
    service, ring, _now, clip = await run_watch(tmp_path, monkeypatch, [there] * 6 + [[]] * 3)
    assert ring.asked[0] == ("before", clip.started_at - 1.0, 270), "what was there before"
    assert all(r == 270 for _k, _a, r in ring.asked), "turned upright like the clip"
    past = service._cameras["street"].past
    assert len(past) == 1 and past[0].ended == "left" and past[0].seen == 6
    assert service.triggers == 1 and service.stays == 1
    keep = read_keeps(service.keep_path)["street"]
    assert keep.since == clip.ended_at and keep.chunk_s == 60.0
    assert keep.until == pytest.approx(past[0].last_seen + 15.0)
    first = clip.model_copy(
        update={
            "source_id": "kept-1",
            "started_at": clip.ended_at,
            "ended_at": clip.ended_at + 60.0,
            "presence": True,
        }
    )
    judging = service.judging(first)
    assert judging is not None and judging.stay == past[0].stay
    assert judging.record["minutes"] == pytest.approx(past[0].minutes(clip.ended_at + 60), abs=0.05)
    assert "stood still in about one place" in judging.context
    assert "watching this house" in judging.context
    second = first.model_copy(
        update={"started_at": first.ended_at, "ended_at": (first.ended_at or 0) + 30.0}
    )
    assert service.judging(second) is None, "evidence: judged a minute ago"
    assert service.evidence(second) == {
        "stay": past[0].stay,
        "since": round(past[0].first_seen, 2),
        "minutes": round(past[0].minutes(second.ended_at or 0), 1),
    }
    elsewhere = first.model_copy(update={"camera": "yard"})
    assert service.judging(elsewhere) is None and service.evidence(elsewhere) is None


async def test_nobody_still_there_ends_the_watch_keeping_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    passing = [(0.9, PASSER_BY)]
    service, _ring, _now, _clip = await run_watch(tmp_path, monkeypatch, [passing, [], []])
    assert service._cameras["street"].past == [] and service.stays == 0
    assert read_keeps(service.keep_path) == {}, "a passer-by keeps nothing"


async def test_a_post_at_the_place_is_never_taken_for_the_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    post = STANDING[0][2]
    service, _ring, _now, _clip = await run_watch(
        tmp_path, monkeypatch, [[(0.6, post)]] * 3, before=[(0.3, post)]
    )
    assert service.stays == 0 and read_keeps(service.keep_path) == {}


async def test_a_new_clip_while_a_stay_goes_on_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [time.time()]
    detector = PlaceDetector([[], *[[(0.8, STANDING[0][2])]] * 100])
    ring = FakeRing(detector, now, tmp_path)
    monkeypatch.setattr(service_module, "latest_frame", ring.latest)
    monkeypatch.setattr(service_module, "frame_at", ring.at)
    gate = asyncio.Event()

    async def sleep(seconds: float) -> None:
        now[0] += seconds
        await gate.wait()

    service = PresenceService(presence_config(tmp_path), detector, clock=lambda: now[0],
                              sleep=sleep)  # fmt: skip
    service.start()
    first = a_clip(tmp_path, now[0] - 30.0, 12.0)
    assert service.seen(first, WALKING_IN)
    for _ in range(50):
        await asyncio.sleep(0)
    watch = service._cameras["street"].watch
    assert watch is not None and watch.established
    passer = first.model_copy(
        update={"source_id": "later", "started_at": now[0] - 5, "ended_at": now[0]}
    )
    assert not service.seen(passer, [Sighting(1.0, 0.8, PASSER_BY)])
    old = first.model_copy(update={"ended_at": now[0] - 500})
    service._cameras["street"].watch = None
    assert not service.seen(old, WALKING_IN), "a clip long gone starts nothing"
    service._cameras["street"].watch = watch
    await service.stop()
    assert watch.ended == "stopped" and read_keeps(service.keep_path)["street"].until <= now[0]


def test_the_judge_is_told_how_long_and_asked_what_they_are_doing() -> None:
    watch = tonight_watch()
    for text, score, box in STANDING:
        watch.look(clock(text), [(score, box)], SETTINGS)
    line = judge_line(watch, CLIP_END + 60, SETTINGS)
    assert "about 66 s (since 22:26:31" in line and "7 looks 15 s apart" in line
    assert line.startswith("Context: ") and "Judge only what these frames show." in line
    assert "about 2 min" in judge_line(watch, CLIP_END + 600, SETTINGS)


# --- the verdict worker ---------------------------------------------------------------------


@dataclass
class FakePresence:
    judge: PresenceJudging | None = None
    started: list[tuple[str, int]] = field(default_factory=list)

    def watches(self, camera: str) -> bool:
        return camera == "cam-now"

    def seen(self, incident: Incident, sightings: Any) -> bool:
        self.started.append((incident.source_id, len(sightings)))
        return True

    def judging(self, incident: Incident) -> PresenceJudging | None:
        return self.judge

    def evidence(self, incident: Incident) -> dict[str, Any] | None:
        return {"stay": "cam-now-1", "since": 1.0, "minutes": 2.0}


class SeeingTriager(ScriptedTriager):
    """A person (or only a fixture) in every clip it is shown."""

    def __init__(self, *, fixture: bool = False) -> None:
        super().__init__()
        self.fixture = fixture

    async def decide(
        self, case: Case, *, camera: str, partial: bool = False
    ) -> tuple[Decision, Observation]:
        self.looked.append((case.incident.source_id, partial))
        frame = SeenFrame(src="activity", t=2.0,
                          dets=[["person", 0.7, [0.1, 0.2, 0.1, 0.2]]])  # fmt: skip
        facts = Facts(person=0.0 if self.fixture else 0.7, fixture=self.fixture)
        klass = TriageClass.later if self.fixture else TriageClass.now
        reason = "fixture" if self.fixture else "person"
        return Decision(klass, reason, reason, facts), Observation(detector="f", frames=[frame])


async def presence_worker(
    tmp_path: Path, presence: FakePresence, triager: ScriptedTriager
) -> tuple[VerdictWorker, CountingJudge, Database, EventIntake]:
    cfg = VidetteConfig.model_validate(
        {
            "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
            "understanding": {"triage": {"enabled": True}},
            "policies": [{"name": "home", "description": "the house"}],
        }
    )
    db = Database(cfg.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    intake = EventIntake(db, bus, media_dir=cfg.storage.media_dir)
    judge = ContextJudge()

    async def backend() -> VlmBackend:
        return VlmBackend.local

    worker = VerdictWorker(
        cfg, bus, db, emit=_emit, backend=backend, judges=lambda _b: judge,
        media_dir=cfg.storage.media_dir, triage=triager, slot_idle=lambda _b: True,
        presence=presence,
    )  # fmt: skip
    return worker, judge, db, intake


@dataclass
class ContextJudge(CountingJudge):
    cases: list[Case] = field(default_factory=list)

    async def judge(self, case: Case, policy: Any) -> Any:
        self.cases.append(case)
        return await super().judge(case, policy)


def a_kept_clip(clip: Path, *, presence: bool = True) -> Incident:
    now = time.time()
    return Incident(
        source="clip-folder", source_id=str(clip), camera="cam-now", started_at=now - 65,
        ended_at=now - 5, media=[str(clip)], presence=presence,
    )  # fmt: skip


async def test_a_kept_clip_not_judged_is_evidence_and_a_person_event(tmp_path: Path) -> None:
    presence = FakePresence()
    worker, judge, db, intake = await presence_worker(tmp_path, presence, ScriptedTriager())
    kept = a_kept_clip(tmp_path / "kept.mp4")
    await intake.handle("incident.closed", kept.model_dump(mode="json"))
    assert await worker.triage(kept) is TriageClass.skip
    row = await db.get_event_by_source(kept.source, kept.source_id)
    assert row is not None and row.intent is not None and row.state == "observed"
    assert row.intent["triage"]["reason"] == "presence_stretch"
    assert row.intent["presence"]["stay"] == "cam-now-1"
    assert row.summary == "not judged on its own: kept while a person stood still"
    assert has_person(row), "the whole stay runs through it"
    assert presence.started == [], "a kept clip starts no watch"
    assert judge.seen == []
    await db.close()


@needs_ffmpeg
async def test_the_kept_clip_of_a_stay_is_judged_once_with_its_line(tmp_path: Path) -> None:
    clip = await make_clip(tmp_path / "kept.mp4", "testsrc2=size=320x180:rate=15", seconds=8)
    judging = PresenceJudging(
        "cam-now-1", [(0.1, 0.2, 0.05, 0.1)], "Context: a person stood still about 2 min.",
        {"stay": "cam-now-1", "since": time.time() - 130, "minutes": 2.1},
    )  # fmt: skip
    presence = FakePresence(judging)
    worker, judge, db, intake = await presence_worker(tmp_path, presence, ScriptedTriager())
    kept = a_kept_clip(clip)
    await intake.handle("incident.closed", kept.model_dump(mode="json"))
    assert await worker.triage(kept) is TriageClass.now
    row = await db.get_event_by_source(kept.source, kept.source_id)
    assert row is not None and row.intent is not None
    assert row.intent["triage"]["reason"] == "person" and row.intent["triage"]["presence"]
    await worker.handle(kept)
    assert len(judge.cases) == 1, "one call, no windows"
    case = judge.cases[0]
    assert case.context == "Context: a person stood still about 2 min."
    assert case.frames is not None and len(case.frames.paths) == 4
    assert case.frames.note is not None and "enlarged on the person" in case.frames.note
    row = await db.get_event_by_source(kept.source, kept.source_id)
    assert row is not None and row.intent is not None
    assert row.intent["presence"]["minutes"] == 2.1 and row.state == "dismissed"
    await db.close()


async def test_a_clip_with_a_person_starts_a_watch_and_a_fixture_does_not(
    tmp_path: Path,
) -> None:
    for fixture, expected in ((False, 1), (True, 0)):
        presence = FakePresence()
        worker, _judge, db, intake = await presence_worker(
            tmp_path / str(fixture), presence, SeeingTriager(fixture=fixture)
        )
        clip = a_kept_clip(tmp_path / "moved.mp4", presence=False)
        await intake.handle("incident.closed", clip.model_dump(mode="json"))
        await worker.triage(clip)
        assert len(presence.started) == expected
        if expected:
            assert presence.started == [(clip.source_id, 1)]
        early = clip.model_copy(update={"source_id": "early", "partial": True})
        await intake.handle("incident.updated", early.model_dump(mode="json"))
        await worker.triage(early)
        assert len(presence.started) == expected, "an early window starts nothing"
        await db.close()


# --- what the alert says --------------------------------------------------------------------


def test_the_alert_says_how_long_they_stood() -> None:
    since = clock("22:26:31")
    line = presence_line({"stay": "s", "since": since, "minutes": 2.4}, now=since + 200)
    assert line == t("alert.presence", minutes=2, since="22:26:31")
    assert line.startswith("Стоит на одном месте около 2 мин")
    assert presence_line({"minutes": 0.2, "since": since}, now=since)
    assert presence_line(None, now=since) is None and presence_line({}, now=since) is None
