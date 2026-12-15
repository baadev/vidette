"""The camera's sound (ADR-0046) and the whole stay of a person: the chain of person events,
the dark stretches, one continuous video with one camera's sound, cut into parts under
Telegram's limit, and the bot's answer to «полное видео». Clips are synthetic (ffmpeg's
test pattern and a sine tone) where a real video is needed."""

from __future__ import annotations

import asyncio
import itertools
import shutil
from pathlib import Path
from typing import Any

import pytest
from test_linked import T0, an_event, clip_at, config

import vidette.assistant.tools as tools_module
from vidette.assistant.agent import _OTHER_CAMERAS, _WHOLE
from vidette.assistant.tools import Tools
from vidette.collect.continuous import continuous_command, detect_command
from vidette.collect.motion import MotionSettings
from vidette.collect.ring import CutPiece, Segment, cut
from vidette.collect.session import record_command
from vidette.db import Database, EventRow
from vidette.ffmpeg import probe, remux_mp4
from vidette.linked import STAY_AFTER_S, STAY_BEFORE_S, Linked, find_stay, stay_of
from vidette.stitch import (
    Piece,
    Stitched,
    Tile,
    _between,
    _split_fitting,
    covered,
    kept,
    part_count,
    plan,
    stitch_whole,
    to_clock,
)

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def row(event_id: str, start: float, end: float, *, persons: int | None = 1, camera: str = "door"
        ) -> EventRow:  # fmt: skip
    intent = {"verdicts": [{"label": "passer_by", "persons": persons}]} if persons else None
    return EventRow(
        id=event_id, camera=camera, started_at=start, ended_at=end, state="dismissed",
        kinds=[], zones=[], geometry={}, summary=None, intent=intent, policy=None,
        feedback=None, snapshot_path=None, clip_path=None,
    )  # fmt: skip


# --- sound in the collector -------------------------------------------------------------


def test_the_collector_asks_for_the_cameras_sound_and_copies_it() -> None:
    ring = continuous_command(
        "ffmpeg", "rtsp://x", Path("/d/ring"), segment_s=60, silence_s=8,
        motion=MotionSettings(), hwaccel=None,
    )  # fmt: skip
    joined = " ".join(ring)
    assert "-allowed_media_types video+audio" in joined
    assert "-map 0:v:0 -map 0:a:0? -c copy -f segment" in joined, "optional: a mute camera too"
    # the motion branch still decodes the picture only
    assert joined.count("-map 0:v:0 -vf") == 1
    session = " ".join(
        record_command("ffmpeg", "rtsp://x", Path("/d/p.part"), max_seconds=9, silence_s=8,
                       max_bytes=9)
    )  # fmt: skip
    assert "-allowed_media_types video+audio" in session and "-map 0:a:0?" in session
    detect = " ".join(
        detect_command("ffmpeg", "rtsp://sub", silence_s=8, motion=MotionSettings(), hwaccel=None)
    )
    assert "-allowed_media_types video " in detect + " " and "0:a" not in detect


async def media(path: Path, seconds: float, *, audio: str | None = "aac", size: str = "320x180"
                ) -> None:  # fmt: skip
    args = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", f"testsrc2=size={size}:rate=15"]  # fmt: skip
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000"]
    args += ["-t", f"{seconds:g}", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-g", "15"]
    if audio == "aac":
        args += ["-c:a", "aac", "-ac", "1"]
    elif audio:
        args += ["-c:a", audio, "-ac", "1", "-ar", "8000"]
    proc = await asyncio.create_subprocess_exec(*args, str(path))
    assert await proc.wait() == 0


@needs_ffmpeg
async def test_a_ring_cut_and_its_mp4_keep_the_sound(tmp_path: Path) -> None:
    segment = tmp_path / "20261130T173400+0200.mkv"
    await media(segment, 6)
    size = segment.stat().st_size
    piece = CutPiece(Segment(segment, 0.0, 6.0, size), 1.0, 5.0)
    clip = tmp_path / "clip.mkv"
    await cut([piece], clip)
    assert (await probe(clip)).audio == "aac"
    mp4 = tmp_path / "clip.mp4"
    await remux_mp4(clip, mp4, hevc=False)
    assert (await probe(mp4)).audio == "aac"


@needs_ffmpeg
async def test_a_sound_mp4_cannot_hold_is_dropped_not_the_clip(tmp_path: Path) -> None:
    clip = tmp_path / "alaw.mkv"
    await media(clip, 3, audio="pcm_alaw")
    mp4 = tmp_path / "alaw.mp4"
    await remux_mp4(clip, mp4, hevc=False)
    info = await probe(mp4)
    assert info.duration_s > 2 and info.audio is None


# --- the stay ---------------------------------------------------------------------------


def test_a_stay_chains_person_events_and_ends_at_a_long_break() -> None:
    rows = [
        row("a", 0, 15),  # arriving
        row("b", 18, 52),
        row("quiet", 53, 60, persons=None),  # nothing judged: does not extend the stay
        row("c", 75, 117),  # 23 s after b
        row("d", 150, 160),  # 33 s after c
        row("later", 245, 260),  # 85 s after d: someone else, another time
        row("street", 170, 200, camera="street"),  # another camera
    ]
    stay = stay_of(rows[2], rows, gap_s=60)
    assert (stay.start, stay.end) == (0, 160)
    assert stay.events == ("a", "b", "quiet", "c", "d") and not stay.cut


def test_a_stay_longer_than_the_limit_keeps_the_event_in_it() -> None:
    rows = [row(str(n), n * 50.0, n * 50.0 + 40) for n in range(60)]  # 50 min of people
    stay = stay_of(rows[40], rows, gap_s=60, max_s=600)
    assert stay.cut and stay.end - stay.start == 600
    assert stay.start <= rows[40].started_at < stay.end


def test_what_is_kept_joined_and_left_out() -> None:
    door = Tile("door", [Piece(Path("a"), 6.2, 21.0), Piece(Path("b"), 23.2, 58.0),
                         Piece(Path("c"), 50.0, 99.5)])  # fmt: skip  # c overlaps b
    assert [(b, f) for _p, b, f in kept(door, 0.0, 100.0)] == [(6.2, 21.0), (23.2, 58.0),
                                                               (58.0, 99.5)]  # fmt: skip
    yard = Tile("yard", [Piece(Path("y"), 30.0, 70.0)])
    union = covered([door, yard], 0.0, 100.0)
    assert union == [(6.2, 21.0), (23.2, 99.5)]
    assert _between(union, 0.0, 100.0) == [(0.0, 6.2), (21.0, 23.2), (99.5, 100.0)]
    stretches = [(6.2, 21.0), (23.2, 99.5)]
    assert to_clock(stretches, 0.0) == 6.2
    assert to_clock(stretches, 14.8) == pytest.approx(21.0)
    assert to_clock(stretches, 15.8) == pytest.approx(24.2), "past the cut: the next stretch"
    assert to_clock(stretches, 999.0) == 99.5


async def test_find_stay_takes_the_chain_and_only_the_same_face_elsewhere(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    db = Database(cfg.storage.database)
    await db.connect()
    for n, at in enumerate((0, 30, 60, 90)):
        clip = clip_at(tmp_path / "a", "door", at, length=25)
        await an_event(db, clip, "door", at, identity=7 if n == 1 else None)
    later = clip_at(tmp_path / "a", "door", 300)
    await an_event(db, later, "door", 300)
    face = clip_at(tmp_path / "c", "yard", 70)
    await an_event(db, face, "yard", 70, identity=7)  # the same face: in
    stranger = clip_at(tmp_path / "b", "street", 40)
    await an_event(db, stranger, "street", 40)  # someone at the same time: out
    me = await db.get_event("ev-door-30")
    assert me is not None
    linked, stay = await find_stay(me, cfg, db)
    t0 = T0.timestamp()
    assert (stay.start, stay.end) == (t0 + 0, t0 + 98)
    assert linked.window.start == t0 - STAY_BEFORE_S
    assert linked.window.end == t0 + 98 + STAY_AFTER_S
    cameras = sorted({c.camera for c in linked.clips})
    assert cameras == ["door", "yard"], "the street had a person, not the same face"
    assert later not in [c.path for c in linked.clips]
    await db.close()


# --- the video --------------------------------------------------------------------------


def test_one_camera_is_joined_back_to_back_with_its_sound(tmp_path: Path) -> None:
    a, mute = tmp_path / "a.mp4", tmp_path / "m.mp4"
    tiles = [Tile("door", [Piece(a, 10.0, 18.0, audio=True), Piece(mute, 20.0, 30.0)])]
    inputs, graph, cameras, *_ = plan(tiles, 5.0, 35.0, sound="door", join=True)
    assert cameras == ["door"] and inputs.count("-i") == 2
    assert "color=c=" not in graph, "no filler frames between the pieces"
    assert graph.count("anullsrc") == 1, "only the mute piece is silent, nothing between"
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[out][aout]" in graph
    _i, quiet, *_rest = plan(tiles, 5.0, 35.0, join=True)
    assert "[v0][v1]concat=n=2:v=1:a=0[out]" in quiet


def test_a_plan_carries_one_cameras_sound_and_silence_where_it_has_none(tmp_path: Path) -> None:
    a, b, mute = tmp_path / "a.mp4", tmp_path / "b.mp4", tmp_path / "m.mp4"
    tiles = [
        Tile("door", [Piece(a, 10.0, 18.0, audio=True), Piece(mute, 20.0, 30.0)]),
        Tile("yard", [Piece(b, 0.0, 40.0, audio=True)]),
    ]
    _inputs, graph, _cameras, _cells, _w, _h = plan(tiles, 5.0, 35.0, sound="door")
    assert "[aout]" in graph and "[0:a:0]" in graph, "the door's first clip's sound"
    assert "[1:a:0]" not in graph, "the door's second clip has no sound: silence"
    assert "[2:a:0]" not in graph, "the yard's sound is not mixed in"
    assert graph.count("anullsrc") == 4, "before, between, the mute clip, after"
    assert "concat=n=5:v=0:a=1[aout]" in graph
    _i, quiet, *_rest = plan(tiles, 5.0, 35.0)
    assert "[aout]" not in quiet


def test_parts_are_planned_under_the_limit() -> None:
    assert part_count(95.5, 49.0) == 3
    assert part_count(50.0, 49.0) == 2


@needs_ffmpeg
async def test_the_whole_stay_of_one_camera_is_its_recording_back_to_back(tmp_path: Path) -> None:
    first, second = tmp_path / "1.mp4", tmp_path / "2.mp4"
    await media(first, 4)
    await media(second, 4, audio=None)  # recorded before sound was on
    tiles = [Tile("door", [Piece(first, 100.0, 104.0, audio=True), Piece(second, 106.0, 110.0)])]
    made = await stitch_whole(
        tiles, 99.0, 111.0, tmp_path / "out" / "v.mp4", max_mb=49, sound="door"
    )
    info = await probe(made.files[0])
    assert (made.width, made.height) == (1920, 1080) and len(made.files) == 1
    assert made.sound and info.audio == "aac"
    assert 7.6 <= info.duration_s <= 8.4, "8 s recorded, not the 12 s of the window"
    assert made.spans == [(100.0, 110.0)]
    assert made.skipped == [(99.0, 100.0), (104.0, 106.0), (110.0, 111.0)]
    # too big for one message: consecutive parts, each under the limit (key frames every
    # second here; the whole stay has one every WHOLE_KEY_S)
    long = tmp_path / "long.mp4"
    await media(long, 8)
    size = long.stat().st_size / 1_000_000
    files, offsets = await _split_fitting(long, 0.0, 8.0, size, size * 0.6)
    assert len(files) >= 2 and all(f.stat().st_size / 1_000_000 <= size * 0.6 for f in files)
    assert offsets[0][0] == 0.0 and offsets[-1][1] == pytest.approx(8.0)
    assert all(x[1] == pytest.approx(y[0]) for x, y in itertools.pairwise(offsets))


@needs_ffmpeg
async def test_a_whole_mosaic_cuts_what_no_camera_recorded(tmp_path: Path) -> None:
    door, yard = tmp_path / "d.mp4", tmp_path / "y.mp4"
    await media(door, 4)
    await media(yard, 3, size="180x320")
    tiles = [
        Tile("door", [Piece(door, 100.0, 104.0, audio=True),
                      Piece(door, 110.0, 112.0, audio=True)]),
        Tile("yard", [Piece(yard, 103.0, 106.0, audio=True)], portrait=True),
    ]  # fmt: skip
    made = await stitch_whole(tiles, 99.0, 113.0, tmp_path / "w" / "m.mp4", max_mb=49,
                              sound="door")  # fmt: skip
    info = await probe(made.files[0])
    assert made.cameras == ["door", "yard"] and info.audio == "aac"
    assert 7.6 <= info.duration_s <= 8.4, "100–106 and 110–112; 106–110 nobody recorded"
    assert made.skipped == [(99.0, 100.0), (106.0, 110.0), (112.0, 113.0)]
    assert not list((tmp_path / "w").glob("m.s*.mp4")), "the stretches are cleaned up"


# --- the bot ----------------------------------------------------------------------------


def test_the_owners_words_ask_for_the_whole_stay() -> None:
    asked = "мне нужно полное видео от начала до конца с этим человеком"
    assert _WHOLE.search(asked)
    for other in ("покажи целиком", "всё время, пока он был у двери", "the full video please"):
        assert _WHOLE.search(other.lower()), other
    assert not _WHOLE.search("другие камеры") and _OTHER_CAMERAS.search("другие камеры")


async def test_send_clips_whole_answers_in_one_message_with_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = config(tmp_path)
    db = Database(cfg.storage.database)
    await db.connect()
    t0 = T0.timestamp()
    for at in (0, 30):
        await an_event(db, clip_at(tmp_path / "a", "door", at, length=20), "door", at)
    parts = [tmp_path / f"p{n}.mp4" for n in (1, 2, 3)]
    seen: dict[str, Any] = {}

    async def fake_whole(linked: Linked, _config: Any, *, now: float | None = None) -> Stitched:
        seen["window"] = linked.window
        w = linked.window
        third = (w.end - w.start) / 3
        spans = [(w.start + n * third, w.start + (n + 1) * third) for n in range(3)]
        skipped = [(w.start, w.start + 1.5), (w.start + 10.0, w.start + 20.0)]
        return Stitched(parts, w.start, w.end, ["door"], [], 1920, 1080, 95.5, spans=spans,
                        skipped=skipped)  # fmt: skip

    monkeypatch.setattr(tools_module, "whole", fake_whole)
    tools = Tools(cfg, db, camera_name=lambda c: {"door": "Входная дверь"}.get(c, c))
    result = await tools.call("send_clips", {"event_id": "ev-door-30", "whole": True})
    assert [m.path for m in result.media] == parts
    assert result.media[0].caption.startswith("Часть 1/3, ")
    summary = result.data["summary"]
    assert summary.startswith("📹 Входная дверь, ") and "всё время" in summary
    assert "без звука" in summary, "the fake video has no sound and says so"
    assert summary.count("пропущено ") == 1 and "записи нет" in summary
    assert "неподвижно стоящий человек запись не запускает" in summary, "a gap is not nobody"
    assert "ничего не записала" not in summary
    assert summary.count("–") == 2, "the 1.5 s cut is not listed, the 10 s one is"
    assert seen["window"].start == t0 - STAY_BEFORE_S
    assert seen["window"].end == t0 + 38 + STAY_AFTER_S
    await db.close()
