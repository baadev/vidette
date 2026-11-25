"""Time to a verdict (ADR-0036): two lanes so the cloud's candidates never wait behind a
local verdict, one event never judged in two lanes at once, the face check in turns, the
judge's stage marks; hardware decoding with a fallback, frames extracted side by side, a
clip read once for the pre-filter and the judge; the local slot's token budget.

Every judge here is a scripted fake: no model, no network, no key."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_judge_modes import ALERT, CAR, PERSON, QUIET, compare_config, rig

import vidette.ffmpeg as ff
from vidette.core.config import VidetteConfig, VlmBackend
from vidette.core.incidents import Incident
from vidette.eval.dataset import load_dataset
from vidette.events.intake import EventIntake
from vidette.triage.track import Sighting
from vidette.verdicts import frames as frames_module
from vidette.verdicts.base import Case, FrameSet, PolicyText, Verdict
from vidette.verdicts.vlm import VlmJudge
from vidette.verdicts.windows import Window
from vidette.verdicts.worker import _LANE, FaceTurns, VerdictWorker, side_by_side
from vidette.vlm.budget import MemoryLedger
from vidette.vlm.client import VlmClient
from vidette.vlm.endpoint import endpoint_for
from vidette.vlm.slotbudget import SIDE_STEP, SlotBudget, jpeg_size, scaled

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE = REPO_ROOT / "datasets" / "synthetic-sample"

# --- the lanes -------------------------------------------------------------------------------


def a_worker(cfg: VidetteConfig) -> VerdictWorker:
    async def nothing(*_a: Any) -> None:
        return None

    return VerdictWorker(
        cfg, None, None, emit=nothing, backend=nothing, judges=lambda _b: None,  # type: ignore[arg-type]
        media_dir=Path("."), max_age_s=math.inf,
    )  # fmt: skip


def test_two_judges_get_two_lanes_and_one_judge_one(tmp_path: Path) -> None:
    assert a_worker(compare_config(tmp_path)).lanes == ("cloud", "local")
    assert a_worker(compare_config(tmp_path, "cloud")).lanes == ("cloud", "local")
    # the local verdict is awaited anyway: one lane, as before
    assert a_worker(compare_config(tmp_path, "local")).lanes == ("all",)
    assert a_worker(VidetteConfig.model_validate({})).lanes == ("all",)


def lane_incident(base: Incident, name: str, *, ago: float = 0.0) -> Incident:
    return base.model_copy(
        update={"source_id": f"{base.source_id}-{name}", "ended_at": (base.ended_at or 0) - ago}
    )


def test_each_lane_takes_only_its_own_clips_newest_first(tmp_path: Path) -> None:
    w = a_worker(compare_config(tmp_path))
    base = Incident.model_validate(
        {"source": "clip-folder", "source_id": "x", "camera": "porch", "started_at": 100.0,
         "ended_at": 110.0, "partial": False}
    )  # fmt: skip
    person_old = lane_incident(base, "p1", ago=5)
    person_new = lane_incident(base, "p2")
    car = lane_incident(base, "car")
    for incident, lane in ((person_old, "cloud"), (person_new, "cloud"), (car, "local")):
        w._lane[incident.key] = lane  # type: ignore[assignment]
        w._enqueue(incident, 0)
    assert w.next_incident(w._pending, lane="local") is car
    assert w.next_incident(w._pending, lane="local") is None
    assert w.next_incident(w._pending, lane="cloud") is person_new
    w._judging.add(person_old.key)  # its early window is being judged in the other lane
    assert w.next_incident(w._pending, lane="cloud") is None, "never twice at once"
    w._judging.clear()
    assert w.next_incident(w._pending, lane="cloud") is person_old


async def test_a_candidate_is_judged_while_the_local_model_still_thinks(tmp_path: Path) -> None:
    """The person's clip goes to the cloud and out while a car's clip is with the local
    model (before ADR-0036 it waited the whole local call: 40 to 60 s)."""
    release = asyncio.Event()
    r = await rig(tmp_path, cloud=ALERT, local=QUIET)

    async def slow(case: Case, policy: PolicyText) -> Verdict:
        r.local.seen.append(case)
        await release.wait()
        return QUIET

    r.local.judge = slow  # type: ignore[method-assign]
    w = r.worker
    car = r.incident.model_copy(update={"source_id": r.incident.source_id + "-car"})
    try:
        intake = EventIntake(r.db, w._bus, media_dir=tmp_path / "media")
        await intake.handle("incident.closed", car.model_dump(mode="json"))
        car_row = await r.db.get_event_by_source(car.source, car.source_id)
        assert car_row is not None
        await r.db.update_event(car_row.id, intent={"triage": CAR})
        r.published.clear()
        w._lane_ready = {lane: asyncio.Event() for lane in w.lanes}
        loops = [asyncio.create_task(w._judge_loop(lane)) for lane in w.lanes]
        w._lane[car.key] = "local"
        w._enqueue(car, 1)
        for _ in range(100):  # the local model has the car
            await asyncio.sleep(0.01)
            if r.local.seen:
                break
        w._lane[r.incident.key] = "cloud"
        w._enqueue(r.incident, 0)
        for _ in range(200):
            await asyncio.sleep(0.01)
            if any(t == "event.confirmed" for t, _p in r.published):
                break
        assert not release.is_set() and w.working, "the car is still with the local model"
        assert [t for t, _p in r.published] == ["event.confirmed"]
        assert r.published[0][1]["id"] == r.row.id
        release.set()
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
    finally:
        await r.db.close()


async def test_the_judge_writes_where_its_time_went(tmp_path: Path) -> None:
    r = await rig(tmp_path, cloud=ALERT, local=QUIET)
    try:
        r.worker._queued[(r.incident.key, False)] = 1.0
        r.worker._prefiltered[(r.incident.key, False)] = (2.0, 3.0)
        row = await r.worker.handle(r.incident)
    finally:
        await r.db.close()
    assert row is not None and row.intent is not None
    timeline = row.intent["timeline"]
    assert (timeline["judge_queued"], timeline["prefilter_started"]) == (1.0, 2.0)
    assert timeline["prefilter_finished"] == 3.0
    marks = ["judge_started", "judge_prepared", "judge_answered", "judge_finished"]
    assert [timeline[m] for m in marks] == sorted(timeline[m] for m in marks)


async def test_an_early_window_and_its_whole_clip_keep_their_own_queue_time(
    tmp_path: Path,
) -> None:
    r = await rig(tmp_path, cloud=ALERT, local=QUIET)
    w = r.worker
    early = r.incident.model_copy(update={"partial": True})
    try:
        w._take(w._raw, ("incident.updated", early.model_dump(mode="json")))
        w._take(w._raw, ("incident.closed", r.incident.model_dump(mode="json")))
    finally:
        await r.db.close()
    assert set(w._queued) == {(r.incident.key, True), (r.incident.key, False)}


async def test_the_face_check_takes_turns_the_cloud_lane_first() -> None:
    order: list[str] = []
    gate = asyncio.Event()

    class Slow:
        async def check(self, case: Any, crops: Any = None) -> Any:
            order.append(case)
            if case == "first":
                await gate.wait()
            return case

    turns = FaceTurns(Slow())  # type: ignore[arg-type]

    async def in_lane(lane: str, name: str) -> Any:
        _LANE.set(lane)  # type: ignore[arg-type]
        return await turns.check(name)

    first = asyncio.create_task(in_lane("local", "first"))
    await asyncio.sleep(0.01)
    local = asyncio.create_task(in_lane("local", "local"))
    await asyncio.sleep(0.01)
    cloud = asyncio.create_task(in_lane("cloud", "cloud"))
    await asyncio.sleep(0.01)
    assert order == ["first"], "one at a time"
    gate.set()
    assert await asyncio.gather(first, local, cloud) == ["first", "local", "cloud"]
    assert order == ["first", "cloud", "local"], "the cloud lane's clip went first"
    assert not turns._busy and not turns._waiting


async def test_a_cancelled_wait_for_the_face_check_passes_its_turn_on() -> None:
    gate = asyncio.Event()

    class Slow:
        async def check(self, case: Any, crops: Any = None) -> Any:
            if case == "first":
                await gate.wait()
            return case

    turns = FaceTurns(Slow())  # type: ignore[arg-type]
    first = asyncio.create_task(turns.check("first"))
    await asyncio.sleep(0.01)
    gone = asyncio.create_task(turns.check("gone"))
    after = asyncio.create_task(turns.check("after"))
    await asyncio.sleep(0.01)
    gone.cancel()
    gate.set()
    assert await first == "first" and await after == "after"
    with pytest.raises(asyncio.CancelledError):
        await gone
    assert not turns._busy and not turns._waiting


# --- reading clips -------------------------------------------------------------------------


async def test_a_failed_hardware_decode_runs_again_on_the_cpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ff.HWACCEL_ENV, "videotoolbox")
    monkeypatch.setattr(ff, "HW", ff.HwDecode())
    calls: list[list[str]] = []

    async def fake_run(args: list[str], *, timeout: float = 60.0) -> tuple[int, bytes, str]:
        calls.append(args)
        return (1, b"", "hw failed") if "-hwaccel" in args else (0, b"ok", "")

    monkeypatch.setattr(ff, "run", fake_run)
    for _ in range(ff.HW_FAILURES_OFF):
        rc, out, _err = await ff.run_decode(lambda hw: ["ffmpeg", *hw, "-i", "x"])
        assert (rc, out) == (0, b"ok")
    assert ff.HW.fallbacks == ff.HW_FAILURES_OFF and ff.HW.off == "hw failed"
    calls.clear()
    assert (await ff.run_decode(lambda hw: ["ffmpeg", *hw, "-i", "x"]))[0] == 0
    assert calls == [["ffmpeg", "-i", "x"]], "off until the next start: the CPU only"


def test_the_hardware_decoder_is_chosen_by_platform_or_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ff, "HW", ff.HwDecode())
    monkeypatch.delenv(ff.HWACCEL_ENV, raising=False)
    monkeypatch.setattr(ff.sys, "platform", "linux")
    assert ff.hwaccel_name() is None and ff.decode_args() == []
    monkeypatch.setattr(ff.sys, "platform", "darwin")
    assert ff.decode_args() == ["-hwaccel", "videotoolbox"]
    monkeypatch.setenv(ff.HWACCEL_ENV, "none")
    assert ff.decode_args() == []
    monkeypatch.setenv(ff.HWACCEL_ENV, "vaapi")
    assert ff.decode_args() == ["-hwaccel", "vaapi"]


async def test_jobs_at_once_keep_their_order_and_their_errors() -> None:
    running = 0
    most = 0

    async def job(n: int) -> int:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01 * (5 - n))
        running -= 1
        if n == 2:
            raise ValueError("two")
        return n

    results = await ff.at_once([lambda n=n: job(n) for n in range(5)], limit=3)  # type: ignore[misc]
    assert [r if not isinstance(r, BaseException) else "error" for r in results] == [
        0, 1, "error", 3, 4,
    ]  # fmt: skip
    assert most == 3
    with pytest.raises(ValueError, match="two"):
        ff.first_error(results)


async def test_a_clip_is_read_once_for_the_pre_filter_and_the_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"x")
    looks: list[Path] = []
    times = [0.0, 0.5, 1.0, 1.5]

    async def fake_probe(video: Path) -> ff.VideoInfo:
        return ff.VideoInfo(2.0, "hevc", 3840, 2160, 2.0, 1)

    async def fake_packets(video: Path, **_kw: Any) -> ff.Packets:
        return ff.Packets(times, [True] * 4)

    async def fake_activity(video: Path, found: ff.Packets) -> tuple[list[int], Any]:
        looks.append(video)
        return [0, 1, 2, 3], frames_module.activity_map([b"\x00" * 4] * 4)

    async def fake_extract(video: Path, at: float, out: Path, **_kw: Any) -> ff.Frame:
        out.write_bytes(b"jpg")
        return ff.Frame(out, at)

    monkeypatch.setattr(frames_module, "probe", fake_probe)
    monkeypatch.setattr(frames_module, "packets", fake_packets)
    monkeypatch.setattr(frames_module, "candidate_activity", fake_activity)
    monkeypatch.setattr(frames_module, "extract_frame_at", fake_extract)
    monkeypatch.setattr(frames_module, "_READ_CACHE", type(frames_module._READ_CACHE)())
    eight, _a = await frames_module.select_with_activity(clip, 8, tmp_path / "a")
    four = await frames_module.select_from_video(clip, 2, tmp_path / "b")
    assert looks == [clip], "the second look reuses the first"
    assert len(eight.paths) == 4 and len(four.paths) == 2
    clip.write_bytes(b"changed")  # another file now: read again
    await frames_module.select_from_video(clip, 2, tmp_path / "c")
    assert len(looks) == 2


# --- the local model's slot ----------------------------------------------------------------


def test_the_slot_budget_picks_the_largest_frames_that_leave_room() -> None:
    budget = SlotBudget()
    frames = [(1280, 720)] * 4
    assert budget.side("door", 5000, frames, 576) == (576, True), "nothing measured yet"
    budget.learn("door", 1943, 5000, [(576, 324)] * 4, context=2048)
    side, fits = budget.side("door", 5000, frames, 576)
    assert fits and side < 576
    room = 2048 - budget.answer
    estimate = budget.estimate("door", 5000, [scaled(f, side) for f in frames])
    assert estimate is not None and estimate <= room
    bigger = budget.estimate("door", 5000, [scaled(f, side + SIDE_STEP) for f in frames])
    assert bigger is not None and bigger > room, "the largest side that fits"
    # a much longer text: nothing fits, the caller drops what it can do without
    assert budget.side("door", 5000 + 3000 * 3, frames, 576) == (384, False)
    assert budget.side("street", 5000, frames, 576) == (576, True), "per camera"


def test_a_jpeg_says_its_size() -> None:
    sof = b"\xff\xc0\x00\x11\x08" + (324).to_bytes(2, "big") + (576).to_bytes(2, "big")
    assert jpeg_size(b"\xff\xd8\xff\xe0\x00\x04ab" + sof + b"\x03" + b"\x00" * 9) == (576, 324)
    assert jpeg_size(b"not a jpeg") is None
    assert scaled((1280, 720), 512) == (512, 288) and scaled((720, 1280), 512) == (288, 512)


class SlotServer:
    """A llama.cpp slot: prompt tokens = text / 3.5 + a token per 28×28 pixels of each
    image; a prompt over the slot is refused (400), one that leaves less room than the
    answer needs is answered until the slot is full (cut off)."""

    def __init__(self, context: int = 2048, answer_tokens: int = 150) -> None:
        self.context = context
        self.answer_tokens = answer_tokens
        self.sides: list[int] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        chars, images = 0, []
        for message in body["messages"]:
            content = message["content"]
            if isinstance(content, str):
                chars += len(content)
                continue
            for part in content:
                if part["type"] == "text":
                    chars += len(part["text"])
                else:
                    images.append(base64.b64decode(part["image_url"]["url"].split(",", 1)[1]))
        sizes = [jpeg_size(image) or (0, 0) for image in images]
        self.sides.append(max(max(s) for s in sizes))
        prompt = round(chars / 3.5) + sum(
            math.ceil(w / 28) * math.ceil(h / 28) for w, h in sizes
        )
        if prompt > self.context:
            error = {"code": 400, "message": f"request ({prompt} tokens) exceeds the available "
                     f"context size ({self.context} tokens), try increasing it",
                     "type": "exceed_context_size_error", "n_prompt_tokens": prompt,
                     "n_ctx": self.context}  # fmt: skip
            return httpx.Response(400, json={"error": error})
        room = self.context - prompt
        answer = json.dumps({"decision": "silent", "label": "nothing",
                             "description": "Nobody.", "confidence": 0.9})  # fmt: skip
        out, finished = self.answer_tokens, "stop"
        if room < self.answer_tokens:
            answer, out, finished = answer[: room // 4], room, "length"
        return httpx.Response(200, json={
            "model": "fake-vlm", "choices": [{"message": {"content": answer},
                                              "finish_reason": finished}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": out},
        })  # fmt: skip


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
async def test_the_local_slot_keeps_room_for_the_answer(tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
        "-i", "testsrc2=size=1280x720:rate=10", "-t", "4", "-pix_fmt", "yuv420p", str(clip),
    )  # fmt: skip
    assert await proc.wait() == 0
    dataset = load_dataset(SAMPLE)
    case = Case(incident=dataset.case(dataset.labels.entries[0]).incident, media=(clip,))
    policy = dataset.policy_text("entry-interest")
    server = SlotServer(context=1450)
    endpoint = endpoint_for(
        VidetteConfig.model_validate({"understanding": {"vlm": {"local": {
            "base_url": "http://slot.test/v1", "model": "fake-vlm", "max_image_side": 640,
        }}}}),
        VlmBackend.local,
    )  # fmt: skip
    http = httpx.AsyncClient(transport=httpx.MockTransport(server.handler))
    judge = VlmJudge(client=VlmClient(endpoint, ledger=MemoryLedger(), http=http),
                     budget=SlotBudget())  # fmt: skip
    first = await judge.judge(case, policy)
    assert not first.abstained and first.vlm_calls == 2, "cut off once, then room was made"
    assert server.sides[1] < server.sides[0] == 640
    second = await judge.judge(case, policy)
    assert not second.abstained and second.vlm_calls == 1, "the next call fits at once"
    # measured at the smaller side, the estimate is closer: as large as still leaves room
    assert server.sides[1] <= server.sides[2] < 640
    assert judge.budget is not None and judge.budget.shrunk == 1 and judge.budget.tight == 0


async def test_a_cloud_judge_sees_every_window_at_once_decided_as_in_turn(
    tmp_path: Path,
) -> None:
    r = await rig(tmp_path, cloud=ALERT, local=QUIET)
    asked: list[float] = []

    async def cloud(case: Case, policy: PolicyText) -> Verdict:
        asked.append(asyncio.get_running_loop().time())
        await asyncio.sleep(0.05)
        first = case.frames is not None and case.frames.paths[0].name == "w1.jpg"
        return ALERT if first else QUIET

    r.cloud.judge = cloud  # type: ignore[method-assign]
    sets = [
        FrameSet([tmp_path / f"w{n}.jpg"], [float(n)], "person", 30.0) for n in (1, 2, 3)
    ]
    windows = [Window(start=n, end=n + 1, times=[n], crop=None, last=n == 1, still_s=0.0)
               for n in (1.0, 2.0, 3.0)]  # fmt: skip
    case = Case(incident=r.incident, triage=PERSON)
    judge = r.worker._judge(VlmBackend.local)
    try:
        assert side_by_side(judge, case)
        assert not side_by_side(judge, replace(case, second_opinion=True))
        policy = r.worker._config.policies[0]
        verdict, shown, record = await r.worker._judge_windows(
            judge, case, policy, ([Sighting(1.0, 0.9, (0.1, 0.1, 0.2, 0.5))], windows, sets)
        )
    finally:
        await r.db.close()
    assert max(asked) - min(asked) < 0.04, "asked side by side"
    assert verdict.alert and shown is sets[0] and record["decided_by"] == 0
    assert len(record["plan"]) == 1, "decided by the first window, as in turn"
    assert verdict.vlm_calls == 3, "every call paid for is counted"
