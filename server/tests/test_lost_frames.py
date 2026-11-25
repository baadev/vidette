"""Frames lost on the way from the camera (ADR-0043).

A camera that drops frames right after a key frame (a busy link: the key frame's burst
fills its send buffer) leaves the rest of that GOP undecodable: every later frame
references a picture that never came. In the middle of a clip the next key frame makes
up for it; after the clip's last key frame nothing does, and an accurate seek there wrote
nothing ("Nothing was written into output file"), so the clip lost its last key frame,
often the moment someone leaves. The clips here are synthetic (ffmpeg's test pattern),
with the loss made by dropping packets after encoding.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from vidette import ffmpeg as ff
from vidette.collect.clips import finalize

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg"
)


def _has_encoder(name: str) -> bool:
    if shutil.which("ffmpeg") is None:
        return False
    listing = subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, check=False
    ).stdout
    return f" {name} " in listing


needs_x265 = pytest.mark.skipif(not _has_encoder("libx265"), reason="needs ffmpeg with libx265")

# H.265 like the cameras': a key frame every second at 10 fps, no B-frames, closed GOPs
X265 = "keyint=10:min-keyint=10:bframes=0:scenecut=0:open-gop=0:log-level=error"


def hevc_clip(path: Path, seconds: float, drop: str) -> Path:
    """`seconds` of H.265 at 10 fps as Matroska, without the packets `drop` names (an
    expression of the packet number n)."""
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10", "-t", f"{seconds:g}",
            "-c:v", "libx265", "-x265-params", X265, "-pix_fmt", "yuv420p",
            "-bsf:v", f"noise=drop='{drop}'", "-f", "matroska", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


@pytest.fixture(autouse=True)
def _cpu_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same decoder on every machine, and no hardware state shared between tests."""
    monkeypatch.setenv(ff.HWACCEL_ENV, "none")
    monkeypatch.setattr(ff, "HW", ff.HwDecode())


@needs_x265
async def test_frames_lost_after_the_last_key_frame_used_to_cost_the_clip_its_last_frame(
    tmp_path: Path,
) -> None:
    # key frames at 0, 1 and 2 s; the three frames after the last one never arrived
    clip = hevc_clip(tmp_path / "lost.mkv", 3, "between(n,21,23)")
    out = tmp_path / "seek.jpg"
    stderr = await ff._seek_frame(clip, 2.5, out, max_side=1280, rotation=0, crop=None)
    assert not out.is_file() and "Nothing was written" in stderr, "the failure as it was"
    assert await ff.last_decodable(clip, 2.5) == pytest.approx(2.0), "only the key frame"
    assert await ff.last_decodable(clip, 1.55) == pytest.approx(1.5), "a whole GOP decodes"

    frame = await ff.extract_frame_at(clip, 2.5, out)
    assert frame.path.is_file() and frame.earlier and frame.at_s == pytest.approx(2.0)
    whole = await ff.extract_frame_at(clip, 1.5, tmp_path / "whole.jpg")
    assert not whole.earlier and whole.at_s == 1.5


@needs_x265
async def test_a_clip_whose_tail_does_not_decode_keeps_four_key_frames(tmp_path: Path) -> None:
    part = tmp_path / ".partial" / "1.mkv.part"
    part.parent.mkdir()
    hevc_clip(part, 3, "between(n,21,23)")
    meta = await finalize(
        part, tmp_path, camera="door", started_at=time.time(), stop_reason="motion",
        min_seconds=1,
    )  # fmt: skip
    assert meta is not None and meta.clip.endswith(".mp4")
    assert len(meta.frames) == 4 and all((tmp_path / f).is_file() for f in meta.frames)
    # 3.0 s in four slices: 0.375, 1.125, 1.875 as asked; 2.625 is the last frame that decodes
    assert meta.frame_times_s[:3] == [0.375, 1.125, 1.875]
    assert meta.frame_times_s[3] == pytest.approx(2.0)


@needs_x265
async def test_instants_that_all_fall_back_to_one_frame_keep_it_once(tmp_path: Path) -> None:
    # one GOP, and only its key frame decodes
    clip = hevc_clip(tmp_path / "key-only.mkv", 1, "between(n,1,3)")
    frames = await ff.extract_frames(clip, ff.frame_times(1.0, 4), tmp_path / "frames")
    assert [frame.at_s for frame in frames] == [0.0]
    assert sorted(p.name for p in (tmp_path / "frames").iterdir()) == ["1.jpg"]


@needs_ffmpeg
async def test_an_instant_past_the_last_frame_of_a_short_clip_gets_the_last_frame(
    tmp_path: Path,
) -> None:
    # 6 frames at 15 fps: 0.4 s long, the last frame at 0.333 s, the fourth instant 0.35 s
    clip = tmp_path / "short.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc=size=160x90:rate=15", "-frames:v", "6",
            "-c:v", "libx264", "-g", "30", "-bf", "0", "-pix_fmt", "yuv420p", str(clip),
        ],
        check=True,
    )  # fmt: skip
    info = await ff.probe(clip)
    times = ff.frame_times(info.duration_s, 4)
    assert times[-1] > 1 / 3
    frames = await ff.extract_frames(clip, times, tmp_path / "frames")
    assert len(frames) == 4 and frames[-1].earlier
    assert frames[-1].at_s == pytest.approx(1 / 3, abs=0.002)


async def test_a_failure_the_cpu_repeats_is_not_the_hardware_decoders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ff.HWACCEL_ENV, "videotoolbox")
    calls: list[list[str]] = []

    async def nothing_there(args: list[str], *, timeout: float = 60.0) -> tuple[int, bytes, str]:
        calls.append(args)
        return 234, b"", "Nothing was written into output file"

    monkeypatch.setattr(ff, "run", nothing_there)
    for _ in range(ff.HW_FAILURES_OFF + 1):
        rc, _out, err = await ff.run_decode(lambda hw: ["ffmpeg", *hw, "-i", "x"])
        assert rc == 234 and "Nothing was written" in err
    assert ff.HW.failing == 0 and ff.HW.off is None, "the decoder stays on"
    assert calls[-2] == ["ffmpeg", "-hwaccel", "videotoolbox", "-i", "x"]
    assert calls[-1] == ["ffmpeg", "-i", "x"], "the CPU was still asked"


def test_a_frame_taken_again_is_dropped_with_its_file(tmp_path: Path) -> None:
    paths = [tmp_path / f"{n}.jpg" for n in range(1, 5)]
    for path in paths:
        path.write_bytes(b"jpg")
    frames = [
        ff.Frame(paths[0], 0.5),
        ff.Frame(paths[1], 1.4),
        ff.Frame(paths[2], 1.4, earlier=True),  # the frame the second one already is
        ff.Frame(paths[3], 1.4, earlier=True),
    ]
    assert ff.unique_frames(frames) == frames[:2]
    assert [p.is_file() for p in paths] == [True, True, False, False]
