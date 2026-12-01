"""Thin async wrappers around the ffmpeg/ffprobe binaries for offline tools.

Used by `vidette collect` (finalize clips, key frames), `vidette label` (contact sheets)
and the VLM judge (frames from a clip). The `vidette serve` container does not ship
ffmpeg (ADR-0009: Vidette decodes nothing live); these helpers raise `MediaToolError`
with an install hint when the binary is missing instead of failing obscurely.

Every command is argument-vector only (no shell), reads nothing from stdin and has a
timeout, so a broken file can never hang a tool.

Reading a clip decodes it with the machine's video decoder when there is one
(`hwaccel_name`: VideoToolbox on a Mac; `VIDETTE_HWACCEL` chooses another or `none`).
On a test deployment's 4K H.265 clips this read key-frame thumbnails four times as fast
and whole clips about twice as fast as the CPU did, and left the CPU to the detectors.
A command that fails with it runs once more without it (`run_decode`); after a few
failures in a row the decoder is not asked again until the process restarts (a failure
the CPU repeats is the file's, not the decoder's, and is not counted). Several frames of
one clip are extracted side by side (`EXTRACT_AT_ONCE`): each seek decodes from its key
frame on its own, so they do not wait for each other.

A frame at an instant is the first one at or after it that decodes. When none does from
there to the end of the clip, it is the last one before it that does (`extract_frame_at`,
ADR-0043): frames lost on the way from the camera leave the rest of their GOP
undecodable, and after a clip's last key frame no later key frame makes up for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import shutil
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 60.0
HWACCEL_ENV = "VIDETTE_HWACCEL"  # auto (default), none, or an ffmpeg -hwaccel name
HW_FAILURES_OFF = 3  # this many hardware-decoded runs failing in a row: software from then on
EXTRACT_AT_ONCE = 4  # frames of one clip extracted side by side



class MediaToolError(Exception):
    """ffmpeg/ffprobe is missing or failed; the message says what to do."""


def binary(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise MediaToolError(
            f"{name} not found on PATH; install ffmpeg (macOS: `brew install ffmpeg`, "
            "Debian/Ubuntu: `apt install ffmpeg`)"
        )
    return path


async def run(
    args: list[str], *, timeout: float = DEFAULT_TIMEOUT_S
) -> tuple[int, bytes, str]:
    """Run to completion; returns (returncode, stdout, stderr). Kills on timeout."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise MediaToolError(f"{Path(args[0]).name} timed out after {timeout:.0f} s") from None
    return proc.returncode or 0, stdout, stderr.decode("utf-8", errors="replace")


# --- hardware decoding ----------------------------------------------------------------------


@dataclass
class HwDecode:
    """How hardware decoding went in this process (`run_decode`)."""

    runs: int = 0  # commands run with the hardware decoder
    fallbacks: int = 0  # of those, failed and run again on the CPU
    failing: int = 0  # failures in a row
    off: str | None = None  # why it is no longer asked (HW_FAILURES_OFF failures in a row)


HW = HwDecode()


def hwaccel_name() -> str | None:
    """The hardware decoder clips are read with: `VIDETTE_HWACCEL` when set (`none` for
    the CPU), else VideoToolbox on macOS, else None (the CPU)."""
    value = os.environ.get(HWACCEL_ENV, "auto").strip().lower()
    if value in ("", "auto"):
        return "videotoolbox" if sys.platform == "darwin" else None
    if value in ("none", "off", "no", "false", "0", "cpu", "software"):
        return None
    return value


def decode_args() -> list[str]:
    """`-hwaccel <name>` for an ffmpeg input that is a video, or nothing (the CPU decodes):
    no decoder configured, or it failed `HW_FAILURES_OFF` times in a row."""
    name = hwaccel_name()
    return [] if name is None or HW.off is not None else ["-hwaccel", name]


async def run_decode(
    build: Callable[[list[str]], list[str]], *, timeout: float = DEFAULT_TIMEOUT_S
) -> tuple[int, bytes, str]:
    """`run` for a command that decodes a video: `build(decode_args())` first, and when
    that fails with a hardware decoder, `build([])` once more on the CPU. Files written
    by the failed run are overwritten (every command here writes with -y).

    Only a failure the CPU does not repeat counts against the hardware decoder: when
    both fail, the file is at fault (no frame decodes where it was asked for, a broken
    file) and the caller reports it."""
    hw = decode_args()
    rc, stdout, stderr = await run(build(hw), timeout=timeout)
    if not hw:
        return rc, stdout, stderr
    HW.runs += 1
    if rc == 0:
        HW.failing = 0
        return rc, stdout, stderr
    HW.fallbacks += 1
    why = stderr.strip()[-160:]
    rc, stdout, stderr = await run(build([]), timeout=timeout)
    if rc != 0:
        return rc, stdout, stderr
    HW.failing += 1
    if HW.failing >= HW_FAILURES_OFF and HW.off is None:
        HW.off = why or "no reason given"
        logger.warning(
            "hardware decoding (%s) failed %d times in a row; clips are decoded on the CPU "
            "until the next start: %s", hw[-1], HW.failing, HW.off,
        )  # fmt: skip
    else:
        logger.info("hardware decoding (%s) failed, the CPU decoded it: %s", hw[-1], why)
    return rc, stdout, stderr


async def at_once[T](
    jobs: Sequence[Callable[[], Awaitable[T]]], limit: int = EXTRACT_AT_ONCE
) -> list[T | BaseException]:
    """Run `jobs` with at most `limit` at a time; results (or the exception each raised)
    in the order of `jobs`. Every job runs to its end: none is left behind half done."""
    gate = asyncio.Semaphore(max(1, limit))

    async def one(job: Callable[[], Awaitable[T]]) -> T:
        async with gate:
            return await job()

    return list(await asyncio.gather(*(one(job) for job in jobs), return_exceptions=True))


def first_error[T](results: Sequence[T | BaseException]) -> list[T]:
    """The results of `at_once`, or the first exception any job raised, raised."""
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return [r for r in results if not isinstance(r, BaseException)]


@dataclass(frozen=True)
class VideoInfo:
    duration_s: float
    codec: str | None
    width: int | None
    height: int | None
    fps: float | None
    size_bytes: int
    start_s: float = 0.0  # the container's first timestamp (seek points are relative to it)
    audio: str | None = None  # the first sound stream's codec, None without sound


ROTATIONS = (0, 90, 180, 270)


def rotation_filter(rotation: int) -> str | None:
    """ffmpeg filter that turns a picture `rotation` degrees clockwise (None for 0)."""
    filters = {0: None, 90: "transpose=clock", 180: "hflip,vflip", 270: "transpose=cclock"}
    if rotation not in filters:
        raise ValueError(f"rotation must be one of {ROTATIONS}, not {rotation}")
    return filters[rotation]


def display_rotation(rotation: int) -> int:
    """`-display_rotation` takes counter-clockwise degrees; ours are clockwise."""
    return {0: 0, 90: -90, 180: 180, 270: 90}[rotation]


def _fps(rate: str | None) -> float | None:
    if not rate or "/" not in rate:
        return None
    num, _, den = rate.partition("/")
    try:
        value = float(num) / float(den)
    except (ValueError, ZeroDivisionError):
        return None
    return round(value, 3) if value > 0 and math.isfinite(value) else None


async def probe(path: Path) -> VideoInfo:
    """Duration and first video stream of a media file; MediaToolError if unreadable."""
    rc, stdout, stderr = await run(
        [
            binary("ffprobe"), "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ],
        timeout=30,
    )  # fmt: skip
    if rc != 0:
        raise MediaToolError(f"ffprobe cannot read {path.name}: {stderr.strip()[-200:]}")
    data = json.loads(stdout or b"{}")
    video = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "video"), None
    )
    rate = None if video is None else video.get("avg_frame_rate") or video.get("r_frame_rate")
    duration = data.get("format", {}).get("duration")
    if duration is None and video is not None:
        duration = video.get("duration")
    try:
        seconds = float(duration) if duration is not None else 0.0
    except ValueError:
        seconds = 0.0
    try:
        start = float(data.get("format", {}).get("start_time", 0.0))
    except (TypeError, ValueError):
        start = 0.0
    return VideoInfo(
        duration_s=seconds if math.isfinite(seconds) else 0.0,
        codec=None if video is None else video.get("codec_name"),
        width=None if video is None else video.get("width"),
        height=None if video is None else video.get("height"),
        fps=_fps(rate),
        size_bytes=path.stat().st_size,
        start_s=start if math.isfinite(start) else 0.0,
        audio=next(
            (
                str(s.get("codec_name") or "unknown")
                for s in data.get("streams", [])
                if s.get("codec_type") == "audio"
            ),
            None,
        ),
    )


@dataclass(frozen=True)
class Packets:
    """The video packets of a file, in presentation order: each one is one frame."""

    times: list[float]  # presentation time, seconds, in the file's own timeline
    keys: list[bool]  # key frame (decodable on its own)


async def packets(path: Path, *, timeout: float = 30.0) -> Packets:
    """Every video packet's time and key flag, read from the container (no decoding).

    About 0.1 s for a two-minute 1080p clip. Packets without a time are skipped."""
    rc, stdout, stderr = await run(
        [
            binary("ffprobe"), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", str(path),
        ],
        timeout=timeout,
    )  # fmt: skip
    if rc != 0:
        raise MediaToolError(f"ffprobe cannot list packets of {path.name}: {stderr.strip()[-200:]}")
    rows: list[tuple[float, bool]] = []
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        time_text, _, flags = line.strip().partition(",")
        try:
            value = float(time_text)
        except ValueError:
            continue
        if math.isfinite(value):
            rows.append((value, "K" in flags))
    rows.sort(key=lambda row: row[0])
    return Packets([row[0] for row in rows], [row[1] for row in rows])


async def packet_times(path: Path) -> list[float]:
    """Presentation times of every video packet, sorted (see `packets`)."""
    return (await packets(path)).times


def frame_times(duration_s: float, count: int) -> list[float]:
    """`count` instants spread evenly over the clip, centred in equal slices."""
    if count <= 0 or duration_s <= 0:
        return []
    return [round(duration_s * (index + 0.5) / count, 3) for index in range(count)]


def scale_filter(max_side: int) -> str:
    """Shrink so the longer side is at most `max_side`, keep the aspect, even dimensions."""
    return (
        f"scale=w='if(gte(iw,ih),min(iw,{max_side}),-2)':"
        f"h='if(gte(iw,ih),-2,min(ih,{max_side}))'"
    )


@dataclass(frozen=True)
class Frame:
    """One extracted picture and where it is in its clip."""

    path: Path
    at_s: float  # seconds from the clip's start: the instant asked for, or (earlier) …
    earlier: bool = False  # … the last frame before it that decodes: none does after it


async def last_decodable(video: Path, at_s: float, *, timeout: float = 30.0) -> float | None:
    """Seconds from the start of `video` of the last frame at or before `at_s` that
    decodes; None when none does. Decodes on the CPU from the key frame before `at_s`
    (from the start of the clip when not even that one decodes), about one GOP: what is
    left of a GOP after frames were lost on the way from the camera is a run of frames
    after its key frame, and the frames after the gap reference pictures that never came."""
    info = await probe(video)
    end = info.start_s + max(0.0, at_s) + 0.001
    for begin in (f"{info.start_s + max(0.0, at_s):.6f}", ""):
        rc, stdout, stderr = await run(
            [
                binary("ffprobe"), "-v", "error", "-select_streams", "v:0",
                "-read_intervals", f"{begin}%{end:.6f}",
                "-show_entries", "frame=pts_time,best_effort_timestamp_time",
                "-of", "csv=p=0", str(video),
            ],
            timeout=timeout,
        )  # fmt: skip
        if rc != 0:
            raise MediaToolError(
                f"ffprobe cannot decode {video.name} up to {at_s:.1f} s: {stderr.strip()[-200:]}"
            )
        decoded: list[float] = []
        for line in stdout.decode("utf-8", errors="replace").splitlines():
            for text in line.strip().split(","):
                try:
                    value = float(text)
                except ValueError:
                    continue
                if math.isfinite(value):
                    decoded.append(value)
                    break
        before = [value for value in decoded if value <= end]
        if before:
            return max(0.0, max(before) - info.start_s)
    return None


async def extract_frame(
    video: Path,
    at_s: float,
    out: Path,
    *,
    max_side: int = 1280,
    rotation: int = 0,
    crop: tuple[float, float, float, float] | None = None,
) -> Path:
    """One JPEG at `at_s` seconds; `extract_frame_at` without the time it was taken at."""
    frame = await extract_frame_at(
        video, at_s, out, max_side=max_side, rotation=rotation, crop=crop
    )
    return frame.path


async def extract_frame_at(
    video: Path,
    at_s: float,
    out: Path,
    *,
    max_side: int = 1280,
    rotation: int = 0,
    crop: tuple[float, float, float, float] | None = None,
) -> Frame:
    """One JPEG at `at_s` seconds, at most `max_side` px on its long side: the first
    frame at or after `at_s` that decodes (accurate seek). When none does from there to
    the end of the clip (frames lost after its last key frame, or `at_s` past its last
    frame), the last frame before `at_s` that does, marked `earlier` with its own time
    (ADR-0043). MediaToolError when no frame up to `at_s` decodes at all.

    `rotation` (clockwise degrees) turns the picture explicitly and ignores rotation
    metadata in the file, so the result is the same whatever the container carries.
    `crop`: only this part of the upright picture (x, y, width, height as fractions),
    taken before shrinking, so a small person keeps the camera's own pixels."""
    stderr = await _seek_frame(video, at_s, out, max_side=max_side, rotation=rotation, crop=crop)
    if out.is_file():
        return Frame(out, at_s)
    try:
        found = await last_decodable(video, at_s)
    except MediaToolError as exc:
        raise MediaToolError(f"cannot extract a frame at {at_s:.1f} s: {exc}") from None
    if found is None:
        raise MediaToolError(f"cannot extract a frame at {at_s:.1f} s: {stderr.strip()[-200:]}")
    # an accurate seek gives the first frame at or after the instant: this one
    stderr = await _seek_frame(
        video, max(0.0, found - 0.0005), out, max_side=max_side, rotation=rotation, crop=crop
    )
    if not out.is_file():
        raise MediaToolError(
            f"cannot extract a frame at {at_s:.1f} s, nor the one at {found:.2f} s before "
            f"it: {stderr.strip()[-200:]}"
        )
    logger.info(
        "%s: no frame decodes from %.2f s to the end; the last one before it, at %.2f s",
        video.name, at_s, found,
    )  # fmt: skip
    return Frame(out, round(found, 3), earlier=True)


async def _seek_frame(
    video: Path,
    at_s: float,
    out: Path,
    *,
    max_side: int,
    rotation: int,
    crop: tuple[float, float, float, float] | None,
) -> str:
    """Write the first frame at or after `at_s` that decodes to `out` (nothing when none
    does); ffmpeg's stderr."""
    out.unlink(missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    turn = rotation_filter(rotation)
    steps = [] if turn is None else [turn]
    if crop is not None:
        x, y, w, h = crop
        steps.append(
            f"crop=w='trunc(iw*{w:.4f}/2)*2':h='trunc(ih*{h:.4f}/2)*2'"
            f":x='iw*{x:.4f}':y='ih*{y:.4f}'"
        )
    steps.append(scale_filter(max_side))
    filters = ",".join(steps)
    no_autorotate = [] if turn is None else ["-noautorotate"]
    ffmpeg = binary("ffmpeg")
    rc, _, stderr = await run_decode(
        lambda hw: [
            ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            *hw, *no_autorotate, "-ss", f"{max(0.0, at_s):.3f}", "-i", str(video),
            "-map", "0:v:0", "-an", "-frames:v", "1", "-vf", filters, "-q:v", "3", str(out),
        ],
        timeout=30,
    )  # fmt: skip
    if rc != 0:
        out.unlink(missing_ok=True)
    return stderr


async def extract_frames(
    video: Path, times: list[float], out_dir: Path, *, max_side: int = 1280, rotation: int = 0
) -> list[Frame]:
    """Numbered JPEGs (1.jpg, 2.jpg, …) at the given instants, `EXTRACT_AT_ONCE` at a
    time (`extract_frame_at` each); MediaToolError (the first one) when any of them could
    not be extracted. Instants that all fall back to the same earlier frame keep it once."""
    jobs = [
        partial(extract_frame_at, video, at, out_dir / f"{index}.jpg", max_side=max_side,
                rotation=rotation)
        for index, at in enumerate(times, start=1)
    ]  # fmt: skip
    return unique_frames(first_error(await at_once(jobs)))


def unique_frames(frames: Sequence[Frame]) -> list[Frame]:
    """`frames` without a picture taken again: an `earlier` frame at the time of one
    before it in the list is the same frame, and its file is deleted."""
    kept: list[Frame] = []
    for frame in frames:
        if frame.earlier and any(abs(k.at_s - frame.at_s) < 0.002 for k in kept):
            frame.path.unlink(missing_ok=True)
            continue
        kept.append(frame)
    return kept


async def sample_frames(
    video: Path, out_dir: Path, *, fps: float, max_frames: int, max_side: int = 1920
) -> list[Path]:
    """Frames at `fps` over the whole clip (fewer per second when that would exceed
    `max_frames`), upright as players show them, as numbered JPEGs. One ffmpeg run."""
    info = await probe(video)
    if info.duration_s <= 0 or max_frames <= 0:
        return []
    rate = min(fps, max_frames / info.duration_s)
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = binary("ffmpeg")
    rc, _, stderr = await run_decode(
        lambda hw: [
            ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            *hw, "-i", str(video), "-map", "0:v:0", "-an",
            "-vf", f"fps={rate:.4f},{scale_filter(max_side)}",
            "-frames:v", str(max_frames), "-q:v", "2", str(out_dir / "%03d.jpg"),
        ],
        timeout=120,
    )  # fmt: skip
    frames = sorted(out_dir.glob("*.jpg"))
    if rc != 0 and not frames:
        raise MediaToolError(f"cannot sample frames from {video.name}: {stderr.strip()[-200:]}")
    return frames


LEAD_S = 0.5  # sound this much before the first picture is cut off a recording (ADR-0049)


async def first_packet_s(path: Path, stream: str) -> float | None:
    """Time of the first packet of `stream` ("v:0", "a:0") in `path`; None when that
    stream has no packet (or no such stream). The container's start_time is not enough:
    a ring segment of a base station's camera says 0 for both streams while its first
    picture is stamped 140 s after its first sound (ADR-0050)."""
    rc, stdout, stderr = await run(
        [
            binary("ffprobe"), "-v", "error", "-select_streams", stream,
            "-read_intervals", "%+#1", "-show_entries", "packet=pts_time,dts_time",
            "-print_format", "json", str(path),
        ],
        timeout=30,
    )  # fmt: skip
    try:
        packets = json.loads(stdout or b"{}").get("packets", [])
    except ValueError:
        packets = []
    for packet in packets:
        for key in ("pts_time", "dts_time"):
            try:
                at = float(packet.get(key))
            except (TypeError, ValueError):
                continue
            if math.isfinite(at):
                return at
    if rc != 0:  # a damaged cluster further on does not hide a packet already read
        raise MediaToolError(f"ffprobe cannot read {path.name}: {stderr.strip()[-200:]}")
    return None


async def video_lead(path: Path) -> float:
    """Seconds of `path` before its first picture: sound a waking camera sent before its
    first key frame (a base station's camera: 18 s on 30.11). 0 when the picture starts
    the file, or when it has no picture or no sound. Measured on the first packets, not
    the streams' start_time (ADR-0050)."""
    video = await first_packet_s(path, "v:0")
    audio = await first_packet_s(path, "a:0")
    if video is None or audio is None:
        return 0.0
    return max(0.0, video - audio)


async def picture_only(src: Path, dst: Path) -> None:
    """`src` as Matroska with its picture alone, starting at its first frame: for a
    recording whose sound came before its picture (a waking camera, ADR-0049). Trimming
    the sound to the picture is not reliable there: such a camera's sound timestamps jump
    (on 30.11 a trimmed copy's sound began 20 s after its picture)."""
    rc, _, stderr = await run(
        [
            binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src), "-map", "0:v:0", "-c", "copy", "-avoid_negative_ts", "make_zero",
            "-f", "matroska", str(dst),
        ],
        timeout=120,
    )  # fmt: skip
    if rc != 0 or not dst.is_file():
        dst.unlink(missing_ok=True)
        raise MediaToolError(
            f"cannot keep the picture of {src.name} alone: {stderr.strip()[-200:]}"
        )


async def remux_mp4(src: Path, dst: Path, *, hevc: bool, rotation: int = 0) -> bool:
    """Copy the streams into a standard, fast-start MP4 (no re-encode).

    H.265 gets the `hvc1` tag, without which Apple players refuse to open the file.
    `rotation` (clockwise degrees) is written as display metadata: the pixels stay as
    the camera sent them, players show them turned. Returns False when this ffmpeg
    cannot write that metadata (older than 6.0) and the MP4 was written without it.

    The camera's sound goes along (ADR-0046). A sound MP4 cannot hold (G.711 from some
    cameras) is dropped on a second try rather than losing the clip.
    """
    tmp = dst.with_name(dst.name + ".tmp")
    tag = ["-tag:v", "hvc1"] if hevc else []
    turns: list[list[str]] = [[]]
    if rotation:
        turns.insert(0, ["-display_rotation:v:0", str(display_rotation(rotation))])
    streams = (["-map", "0:v:0", "-map", "0:a:0?"], ["-map", "0:v:0"])
    stderr = ""
    for turn in turns:
        for mapping in streams:
            rc, _, stderr = await run(
                [
                    binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                    *turn, "-i", str(src), *mapping, "-c", "copy", *tag,
                    "-movflags", "+faststart", "-f", "mp4", str(tmp),
                ],
                timeout=120,
            )  # fmt: skip
            if rc == 0 and tmp.is_file():
                tmp.replace(dst)
                return bool(turn) or not rotation
            tmp.unlink(missing_ok=True)
    raise MediaToolError(f"cannot remux {src.name} to MP4: {stderr.strip()[-200:]}")


async def cut_head(
    src: Path, dst: Path, seconds: float, *, hevc: bool, rotation: int = 0
) -> None:
    """The first `seconds` of `src` (it may still be growing) as a fast-start MP4, stream
    copy, written to a temporary name and renamed: a reader never sees half a file. With
    the camera's sound when MP4 can hold it (ADR-0046), else without."""
    tmp = dst.with_name(dst.name + ".tmp")
    tag = ["-tag:v", "hvc1"] if hevc else []
    turn = ["-display_rotation:v:0", str(display_rotation(rotation))] if rotation else []
    rc, stderr = 1, ""
    for mapping in (["-map", "0:v:0", "-map", "0:a:0?"], ["-map", "0:v:0"]):
        rc, _, stderr = await run(
            [
                binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                *turn, "-i", str(src), *mapping, "-t", f"{seconds:g}", "-c", "copy", *tag,
                "-movflags", "+faststart", "-f", "mp4", str(tmp),
            ],
            timeout=60,
        )  # fmt: skip
        if rc == 0 and tmp.is_file():
            break
        tmp.unlink(missing_ok=True)
    if rc != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise MediaToolError(
            f"cannot cut the first {seconds:g} s of {src.name}: {stderr.strip()[-200:]}"
        )
    tmp.replace(dst)


async def jpeg(src: Path, *, max_side: int) -> bytes:
    """An image (or a video's first frame) as JPEG bytes, shrunk to `max_side`."""
    rc, stdout, stderr = await run(
        [
            binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error",
            "-i", str(src), "-map", "0:v:0", "-an", "-frames:v", "1",
            "-vf", scale_filter(max_side),
            "-q:v", "4", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1",
        ],
        timeout=30,
    )  # fmt: skip
    if rc != 0 or not stdout:
        raise MediaToolError(f"cannot read {src.name} as an image: {stderr.strip()[-200:]}")
    return stdout


async def rgb_tile(sources: list[Path], *, width: int, height: int) -> bytes:
    """Each source scaled into a `width`×`height` box (letterboxed), as raw RGB24 rows,
    stacked vertically: len(sources) * width * height * 3 bytes."""
    out = bytearray()
    for src in sources:
        rc, stdout, stderr = await run(
            [
                binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error",
                "-i", str(src), "-map", "0:v:0", "-an", "-frames:v", "1",
                "-vf", (
                    f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x1b1f27"
                ),
                "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
            ],
            timeout=30,
        )  # fmt: skip
        if rc != 0 or len(stdout) != width * height * 3:
            raise MediaToolError(f"cannot decode {src.name}: {stderr.strip()[-200:]}")
        out += stdout
    return bytes(out)
