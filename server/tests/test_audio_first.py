"""A waking camera's sound can come before its first picture (ADR-0049): clips and early
windows keep the picture alone from its first frame, and every frame extraction reads the
video stream even when the sound is stream 0. Synthetic media only (ffmpeg's test pattern
and a sine tone)."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from vidette.collect.clips import finalize, write_early
from vidette.ffmpeg import extract_frame_at, first_packet_s, probe, sample_frames, video_lead

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
LEAD = 3.0


async def audio_first(path: Path, *, seconds: float = 8.0, lead: float = LEAD) -> None:
    """Sound from 0 s as stream 0, the picture from `lead` s as stream 1: what a camera
    behind a base station sends while its first key frame is on the way."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000",
        "-itsoffset", f"{lead:g}", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=15",
        "-map", "0:a", "-map", "1:v", "-t", f"{seconds:g}",
        "-c:a", "aac", "-ac", "1", "-c:v", "libx264", "-g", "15", "-pix_fmt", "yuv420p",
        "-f", "matroska", str(path),
    )  # fmt: skip
    assert await proc.wait() == 0


@needs_ffmpeg
async def test_frames_come_from_the_picture_even_when_sound_is_stream_zero(
    tmp_path: Path,
) -> None:
    clip = tmp_path / "part.mkv"
    await audio_first(clip)
    assert await video_lead(clip) == pytest.approx(LEAD, abs=0.1)
    frame = await extract_frame_at(clip, 1.0, tmp_path / "f" / "1.jpg")
    assert frame.path.is_file()
    sampled = await sample_frames(clip, tmp_path / "s", fps=1.0, max_frames=4)
    assert sampled, "the video stream is read, not the sound"


@needs_ffmpeg
async def test_a_clip_starts_at_its_first_picture_and_its_time_moves_with_it(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "cam"
    part = tmp_path / "part.mkv"
    await audio_first(part)
    meta = await finalize(
        part, dataset, camera="yard", started_at=1000.0, stop_reason="motion", min_seconds=1.0
    )
    assert meta is not None
    clip = dataset / meta.clip
    info = await probe(clip)
    assert info.codec == "h264" and info.audio is None, "a waking camera's sound is left out"
    assert 4.5 <= info.duration_s <= 5.5, "8 s recorded, 3 s of it sound only"
    assert info.start_s == pytest.approx(0.0, abs=0.05)
    assert meta.started_at.timestamp() == pytest.approx(1000.0 + LEAD, abs=0.1)
    assert len(meta.frames) >= 4 and all((dataset / f).is_file() for f in meta.frames)


@needs_ffmpeg
async def test_an_early_window_starts_at_the_picture_not_in_the_sound(tmp_path: Path) -> None:
    dataset = tmp_path / "cam"
    part = tmp_path / "growing.mkv"
    await audio_first(part)
    meta = await write_early(
        part, dataset, entry_id="e1", camera="yard", started_at=1000.0, window_s=2.0
    )
    assert meta is not None
    early = dataset / meta.clip
    assert (await probe(early)).codec == "h264", "the window holds a picture"
    frame = await extract_frame_at(early, 0.5, tmp_path / "e.jpg")
    assert frame.path.is_file()
    assert meta.started_at.timestamp() == pytest.approx(1000.0 + LEAD, abs=0.1)


# --- a base station's ring: sound and picture stamped minutes apart (ADR-0050) ---------


@needs_ffmpeg
async def test_the_lead_is_read_from_the_first_packets(tmp_path: Path) -> None:
    clip = tmp_path / "part.mkv"
    await audio_first(clip)
    assert await first_packet_s(clip, "v:0") == pytest.approx(LEAD, abs=0.1)
    assert await first_packet_s(clip, "a:0") == pytest.approx(0.0, abs=0.1)
    silent = tmp_path / "picture.mkv"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10", "-t", "2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-f", "matroska", str(silent),
    )  # fmt: skip
    assert await proc.wait() == 0
    assert await first_packet_s(silent, "a:0") is None
    assert await video_lead(silent) == 0.0


@needs_ffmpeg
async def test_an_early_window_cut_before_the_picture_is_not_written(tmp_path: Path) -> None:
    """The yard on 1.12: the ring was cut by the sound's time while the picture was stamped
    minutes later, so the early window kept a video track with no frame in it, and every
    check on it failed. Such a window is now not written; the clip follows as usual."""
    segment = tmp_path / "segment.mkv"
    await audio_first(segment, seconds=10.0, lead=6.0)
    listing = tmp_path / "cut.ffconcat"
    listing.write_text(f"ffconcat version 1.0\nfile '{segment}'\ninpoint 0.000\noutpoint 3.000\n")
    part = tmp_path / "early.mkv"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(listing),
        "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-avoid_negative_ts", "make_zero",
        "-f", "matroska", str(part),
    )  # fmt: skip
    assert await proc.wait() == 0
    dataset = tmp_path / "cam"
    meta = await write_early(
        part, dataset, entry_id="e2", camera="yard", started_at=1000.0, window_s=2.0
    )
    assert meta is None
    assert not list((dataset / ".early").glob("e2.*"))
