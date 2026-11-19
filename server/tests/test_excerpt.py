"""The clip under an alert is the part about it (vidette.telegram.excerpt): where the
excerpt is, how it is cut, and the bot sending it with the whole clip on request."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from test_telegram import alert, bot, callback, event
from test_triage import needs_ffmpeg

from vidette.db import EventRow
from vidette.ffmpeg import probe
from vidette.telegram.excerpt import Span, cut, excerpt, prune, span_for

BOX = [0.4, 0.3, 0.1, 0.4]


def row(
    *,
    seen: Sequence[float] = (),
    subject: Sequence[float] = (),
    person_at: float | None = None,
    album: Sequence[float] = (),
    frames: Sequence[float] = (),
) -> EventRow:
    verdict: dict[str, Any] = {"policy": "home", "alert": True, "subject_at_s": list(subject),
                               "person_at_s": person_at}  # fmt: skip
    intent: dict[str, Any] = {
        "verdicts": [verdict],
        "triage": {"observed": {"persons": [[t, 0.8, *BOX] for t in seen]}},
        "album": [{"path": "a.jpg", "t": t} for t in album],
        "frames": [{"path": "f.jpg", "t": t} for t in frames],
    }
    return EventRow(id="ev", camera="yard", started_at=1000.0, ended_at=1120.0,
                    state="confirmed", kinds=[], zones=[], geometry={}, summary=None,
                    intent=intent, policy="home", feedback=None, snapshot_path=None,
                    clip_path=None)  # fmt: skip


def test_the_excerpt_runs_from_before_the_first_sighting_to_after_the_last() -> None:
    # the person on the stairs 97 to 112.7 s into a 2-minute recording, the subject at 105
    found = span_for(row(seen=[97.6, 97.9, 112.7], subject=[105.3], person_at=97.0),
                     duration=120.0, pad=4.0, longest=25.0)  # fmt: skip
    assert found == Span(93.0, 116.7, "person")


def test_a_presence_longer_than_the_limit_keeps_what_the_alert_is_about() -> None:
    # someone at 0 to 11 s, a stray detection at 117 s; the judge's subject at 9.4 s
    found = span_for(row(seen=[1.0, 4.0, 7.0, 11.0, 116.9], subject=[4.4, 9.4]),
                     duration=118.0, pad=4.0, longest=25.0)  # fmt: skip
    assert found is not None and found.start == 0.0 and found.end == 25.0
    # a person all through a long clip: the window holds the subject, at most 25 s
    walking = span_for(row(seen=[float(t) for t in range(10, 100, 2)], subject=[80.0]),
                       duration=120.0, pad=4.0, longest=25.0)  # fmt: skip
    assert walking is not None and walking.length == pytest.approx(25.0)
    assert walking.start <= 80.0 <= walking.end


def test_without_sightings_a_short_window_around_the_best_frame_never_the_whole_clip() -> None:
    assert span_for(row(album=[40.0]), duration=120.0, pad=4.0, longest=25.0) == Span(
        35.0, 45.0, "frame"
    )
    assert span_for(row(frames=[5.0, 30.0, 60.0, 118.0]), duration=120.0, pad=4.0,
                    longest=25.0) == Span(110.0, 120.0, "frame")  # fmt: skip
    assert span_for(row(), duration=120.0, pad=4.0, longest=25.0) == Span(0.0, 25.0, "head")


def test_a_short_clip_or_cutting_off_sends_the_whole_clip() -> None:
    assert span_for(row(seen=[3.0]), duration=12.0, pad=4.0, longest=25.0) is None
    assert span_for(row(seen=[3.0]), duration=120.0, pad=4.0, longest=0.0) is None


def test_the_window_stays_inside_the_recording() -> None:
    near_end = span_for(row(seen=[118.0], subject=[118.0]), duration=120.0, pad=4.0,
                        longest=25.0)  # fmt: skip
    assert near_end == Span(112.0, 120.0, "person"), "moved inside, as long as it was"


def test_old_excerpts_are_removed(tmp_path: Path) -> None:
    old, new = tmp_path / "old.mp4", tmp_path / "new.mp4"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    os.utime(old, (time.time() - 4 * 86400, time.time() - 4 * 86400))
    assert prune(tmp_path) == 1 and not old.exists() and new.exists()


async def make_video(path: Path, *, seconds: int, gop: int) -> Path:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
        "-i", "testsrc2=size=320x240:rate=10", "-t", str(seconds), "-c:v", "libx264",
        "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-pix_fmt", "yuv420p",
        str(path),
    )  # fmt: skip
    assert await proc.wait() == 0
    return path


@needs_ffmpeg
async def test_a_cut_copies_from_the_key_frame_before_or_re_encodes(tmp_path: Path) -> None:
    keyed = await make_video(tmp_path / "keyed.mp4", seconds=60, gop=20)  # a key frame every 2 s
    started = await cut(keyed, tmp_path / "a.mp4", 31.0, 45.0)
    assert started == pytest.approx(30.0, abs=0.15), "stream copy from the key frame before"
    assert (await probe(tmp_path / "a.mp4")).duration_s == pytest.approx(15.0, abs=0.3)
    sparse = await make_video(tmp_path / "sparse.mp4", seconds=60, gop=600)  # only at 0 s
    started = await cut(sparse, tmp_path / "b.mp4", 31.0, 45.0)
    assert started == 31.0, "too far from a key frame: re-encoded from the start exactly"
    assert (await probe(tmp_path / "b.mp4")).duration_s == pytest.approx(14.0, abs=0.3)


@needs_ffmpeg
async def test_excerpts_are_shared_and_a_broken_clip_says_so(tmp_path: Path) -> None:
    clip = await make_video(tmp_path / "clip.mp4", seconds=60, gop=20)
    first = await excerpt(row(seen=[30.0, 34.0], subject=[32.0]), clip, tmp_path / "x",
                          pad=4.0, longest=25.0)  # fmt: skip
    assert first is not None and first.path.is_file()
    assert first.duration == pytest.approx(60, abs=0.2)
    assert first.record() == {"from": 26.0, "to": 38.0, "of": pytest.approx(60, abs=0.2),
                              "why": "person"}  # fmt: skip
    again = await excerpt(row(seen=[30.0, 34.0], subject=[32.0]), clip, tmp_path / "x",
                          pad=4.0, longest=25.0)  # fmt: skip
    assert again is not None and again.path == first.path
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    with pytest.raises(Exception, match="ffprobe"):
        await excerpt(row(seen=[30.0]), broken, tmp_path / "x", pad=4.0, longest=25.0)


@needs_ffmpeg
async def test_the_alert_sends_the_excerpt_and_the_whole_clip_on_request(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    sightings = {"triage": {"observed": {"persons": [[t, 0.8, *BOX] for t in (40.0, 44.0)]}}}
    event_id = await event(b, "20260115-101500", extra=sightings)
    stored = await b.db.get_event(event_id)
    assert stored is not None and stored.clip_path is not None
    whole = Path(stored.clip_path)
    await make_video(tmp_path / "long.mp4", seconds=90, gop=20)
    (tmp_path / "long.mp4").replace(whole)
    sent = await alert(b, event_id)
    message = sent[0]
    assert message is not None
    videos = [
        name for call in b.fake.calls for name, _data in call.files.values()
        if name.endswith(".mp4")
    ]  # fmt: skip
    assert videos and videos[0] != whole.name and videos[0].startswith(event_id), videos
    assert message.data["excerpt"]["from"] == pytest.approx(36.0, abs=0.2)
    assert message.data["excerpt"]["to"] == 48.0
    markup = json.dumps([c.params.get("reply_markup") for c in b.fake.calls], ensure_ascii=False)
    assert "Весь ролик · 1:30" in markup, "the button says how long the whole clip is"
    await b.service.handle_update(callback(b, message, "v"))
    await b.service.media_settled()
    for _ in range(50):  # the whole clip goes off the update loop
        if any(name == whole.name for c in b.fake.calls for name, _d in c.files.values()):
            break
        await asyncio.sleep(0.05)
    assert any(name == whole.name for c in b.fake.calls for name, _d in c.files.values())
    await b.db.close()
