"""`vidette camera setup-reolink`: a new Reolink camera ready for `vidette collect`.

One command, in this order:

1. log in with the credentials file and read the camera's model, firmware and name;
2. turn on what Vidette needs and new firmware ships off: RTSP (the collector) and ONVIF
   (other tools); the HTTPS API answering is what this command already relies on;
3. read the main and sub stream settings (resolution, codec, frame rate);
4. optionally set the zoom, then sweep the focus around where autofocus settled and keep
   the sharpest position for a region of the picture (`--focus-region`, fractions of the
   frame as the camera sends it), measured with ffmpeg's `blurdetect` on one frame per
   position; autofocus is then switched off so the night (IR) does not move it again;
5. write the main and sub stream URL files (chmod 600), never over an existing file
   without `--force`;
6. print the collector command (detection on the sub-stream; `--max-size` sized to what
   the disk has free above the 10 GB floor, at most 15 GB) and the `camera_ai` snippet.

`--dry-run` only reads: nothing on the camera changes and no file is written. Frames are
measured on this machine and deleted; nothing is sent anywhere.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from vidette.cameraai.reolink import CameraApiError, Credentials, ReolinkApi
from vidette.ffmpeg import MediaToolError, binary

Say = Callable[[str], None]
Grab = Callable[[str, Path], Awaitable[None]]  # rtsp url, out.jpg
Blur = Callable[[Path, tuple[float, float, float, float]], Awaitable[float | None]]
Sleep = Callable[[float], Awaitable[None]]
FreeBytes = Callable[[Path], int]
MAIN, SUB = "h264Preview_01_main", "h264Preview_01_sub"


@dataclass(frozen=True)
class SetupOptions:
    name: str
    host: str
    rtsp_port: int = 554
    url_dir: Path = Path("~/.config/vidette")
    credentials_file: Path = Path("~/.config/vidette/reolink.env")
    dataset_root: Path = Path("~/vidette-data")
    zoom: int | None = None  # zoom position to set first; None: leave it
    focus_region: tuple[float, float, float, float] | None = None  # x, y, w, h
    focus_spread: int = 2  # positions on each side of where autofocus settled
    focus_step: int = 8
    settle_s: float = 6.0  # after a zoom or focus move, before a frame is grabbed
    rotate: int = 0
    dry_run: bool = False
    force: bool = False


@dataclass
class SetupReport:
    info: dict[str, Any] = field(default_factory=dict)
    enabled: list[str] = field(default_factory=list)
    streams: dict[str, str] = field(default_factory=dict)
    focus: list[tuple[int, float | None]] = field(default_factory=list)
    focus_set: int | None = None
    files: list[Path] = field(default_factory=list)
    command: str = ""


def rtsp_url(credentials: Credentials, host: str, port: int, stream: str) -> str:
    user = quote(credentials.username, safe="")
    password = quote(credentials.password, safe="")
    return f"rtsp://{user}:{password}@{host}:{port}/{stream}"


def parse_region(text: str) -> tuple[float, float, float, float]:
    parts = [float(p) for p in text.split(",")]
    if len(parts) != 4 or not all(0 <= p <= 1 for p in parts):
        raise ValueError("--focus-region takes X,Y,W,H as fractions of the frame (0..1)")
    x, y, w, h = parts
    if w <= 0 or h <= 0 or x + w > 1 or y + h > 1:
        raise ValueError("--focus-region must lie inside the frame")
    return x, y, w, h


async def ffmpeg_grab(url: str, out: Path) -> None:
    proc = await asyncio.create_subprocess_exec(
        binary("ffmpeg"), "-loglevel", "error", "-y", "-rtsp_transport", "tcp", "-i", url,
        "-frames:v", "1", "-q:v", "2", str(out),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    try:
        await asyncio.wait_for(proc.wait(), timeout=60)
    except TimeoutError:
        proc.kill()
        raise MediaToolError("no frame from the camera within 60 s") from None
    if proc.returncode != 0 or not out.is_file():
        raise MediaToolError("no frame from the camera (is RTSP on?)")


async def ffmpeg_blur(image: Path, region: tuple[float, float, float, float]) -> float | None:
    """ffmpeg's blur estimate of a region (lower is sharper); None when it gave none."""
    x, y, w, h = region
    crop = f"crop=iw*{w:g}:ih*{h:g}:iw*{x:g}:ih*{y:g},blurdetect"
    proc = await asyncio.create_subprocess_exec(
        binary("ffmpeg"), "-hide_banner", "-i", str(image), "-vf", crop, "-f", "null", "-",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    _out, err = await proc.communicate()
    found = re.findall(r"blur mean: ([0-9.]+)", err.decode("utf-8", errors="replace"))
    return float(found[-1]) if found else None


def _stream_line(enc: dict[str, Any], key: str) -> str:
    stream = enc.get(key) or {}
    size = stream.get("size") or "?"
    return f"{size} {stream.get('vType') or ''} {stream.get('frameRate') or '?'} fps".strip()


async def enable_ports(api: ReolinkApi, *, dry_run: bool) -> list[str]:
    """RTSP and ONVIF on; returns what was (or, dry, would be) turned on."""
    ports = (await api.call("GetNetPort", {}, action=0)).get("NetPort") or {}
    missing = [k for k in ("rtspEnable", "onvifEnable") if ports.get(k) == 0]
    if missing and not dry_run:
        await api.call("SetNetPort", {"NetPort": {**ports, **dict.fromkeys(missing, 1)}})
    return [k.removesuffix("Enable").upper() for k in missing]


async def sweep_focus(
    api: ReolinkApi,
    url: str,
    options: SetupOptions,
    *,
    grab: Grab,
    blur: Blur,
    sleep: Sleep,
    say: Say,
) -> tuple[list[tuple[int, float | None]], int | None]:
    """Positions around where autofocus settled, the sharpest kept, autofocus off. Returns
    every (position, blur) and the position set (None: nothing changed)."""
    assert options.focus_region is not None
    if options.zoom is not None and not options.dry_run:
        await api.call("SetAutoFocus", {"AutoFocus": {"channel": 0, "disable": 0}})
        await api.call(
            "StartZoomFocus", {"ZoomFocus": {"channel": 0, "op": "ZoomPos", "pos": options.zoom}}
        )
        await sleep(options.settle_s + 4)  # autofocus settles after the zoom
    state = (await api.call("GetZoomFocus", {"channel": 0}, action=0)).get("ZoomFocus") or {}
    centre = int((state.get("focus") or {}).get("pos") or 0)
    say(f"zoom {(state.get('zoom') or {}).get('pos')}, autofocus settled at focus {centre}")
    spread = options.focus_spread * options.focus_step
    positions = sorted({max(0, centre + d) for d in range(-spread, spread + 1, options.focus_step)})
    if options.dry_run:
        say(f"dry run: would try focus {', '.join(map(str, positions))} and keep the sharpest")
        return [], None
    await api.call("SetAutoFocus", {"AutoFocus": {"channel": 0, "disable": 1}})
    found: list[tuple[int, float | None]] = []
    with tempfile.TemporaryDirectory(prefix="vidette-focus-") as tmp:
        for position in positions:
            await api.call(
                "StartZoomFocus", {"ZoomFocus": {"channel": 0, "op": "FocusPos", "pos": position}}
            )
            await sleep(options.settle_s)
            frame = Path(tmp) / f"focus-{position}.jpg"
            try:
                await grab(url, frame)
                score = await blur(frame, options.focus_region)
            except MediaToolError as exc:
                say(f"  focus {position}: no frame ({exc})")
                score = None
            finally:
                frame.unlink(missing_ok=True)
            found.append((position, score))
            say(f"  focus {position}: blur {score if score is not None else '-'}")
    scored = [(p, s) for p, s in found if s is not None]
    best = min(scored, key=lambda ps: ps[1])[0] if scored else centre
    await api.call("StartZoomFocus", {"ZoomFocus": {"channel": 0, "op": "FocusPos", "pos": best}})
    return found, best


def _write_url(path: Path, url: str, *, force: bool) -> None:
    if path.exists() and not force:
        raise FileExistsError(f"{path} exists; pass --force to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(url + "\n")
    path.chmod(0o600)


GB = 1024**3
MIN_FREE_GB = 10  # the collector's floor (--min-free)
RING_GB = 1  # --ring-size suggested for a 4K camera (about 1 MB/s: ~15 min of lookback)


def suggest_max_size_gb(free_bytes: int, *, cap_gb: int = 15) -> int:
    """A `--max-size` for a new camera's clips that fits beside what is already on the
    disk: what is free above the floor and the ring, at most `cap_gb`, at least 1."""
    room = free_bytes / GB - MIN_FREE_GB - RING_GB
    return max(1, min(cap_gb, int(room)))


def collector_command(
    options: SetupOptions, main_file: Path, sub_file: Path, *, max_size_gb: int = 15
) -> str:
    dataset = options.dataset_root / options.name.replace("_", "-")
    parts = [
        "vidette collect", str(dataset), f"--camera {options.name}",
        f"--url-file {main_file}", f"--detect-url-file {sub_file}", "--continuous",
        *([f"--rotate {options.rotate}"] if options.rotate else []),
        f"--ring-size {RING_GB}GB --max-size {max_size_gb}GB --min-free {MIN_FREE_GB}GB",
        "--prune-oldest --early 8s",
    ]  # fmt: skip
    return " ".join(parts)


async def setup_reolink(
    api: ReolinkApi,
    credentials: Credentials,
    options: SetupOptions,
    *,
    say: Say = print,
    grab: Grab = ffmpeg_grab,
    blur: Blur = ffmpeg_blur,
    sleep: Sleep = asyncio.sleep,
    free_bytes: FreeBytes | None = None,
) -> SetupReport:
    report = SetupReport()
    if free_bytes is None:
        free_bytes = _free_bytes
    info = await api.device_info()
    report.info = {k: info.get(k) for k in ("model", "name", "firmVer", "hardVer")}
    say(
        f"camera at {options.host}: {info.get('model')} «{info.get('name')}», "
        f"firmware {info.get('firmVer')}"
    )
    report.enabled = await enable_ports(api, dry_run=options.dry_run)
    if report.enabled:
        verb = "would turn on" if options.dry_run else "turned on"
        say(f"{verb}: {', '.join(report.enabled)}")
        if not options.dry_run:
            await sleep(3)  # the camera restarts the services
    else:
        say("RTSP and ONVIF are on")
    try:
        enc = (await api.call("GetEnc", {"channel": 0}, action=0)).get("Enc") or {}
        report.streams = {"main": _stream_line(enc, "mainStream"),
                          "sub": _stream_line(enc, "subStream")}  # fmt: skip
        say(f"streams: main {report.streams['main']}, sub {report.streams['sub']}")
    except CameraApiError as exc:
        say(f"stream settings not read: {exc}")
    main_url = rtsp_url(credentials, options.host, options.rtsp_port, MAIN)
    if options.focus_region is not None:
        report.focus, report.focus_set = await sweep_focus(
            api, main_url, options, grab=grab, blur=blur, sleep=sleep, say=say
        )
        if report.focus_set is not None:
            say(f"focus set to {report.focus_set}, autofocus off")
    url_dir = options.url_dir.expanduser()
    main_file = url_dir / f"rtsp-url-{options.name}"
    sub_file = url_dir / f"rtsp-url-{options.name}-sub"
    if options.dry_run:
        say(f"dry run: would write {main_file} and {sub_file} (chmod 600)")
    else:
        _write_url(main_file, main_url, force=options.force)
        _write_url(sub_file, rtsp_url(credentials, options.host, options.rtsp_port, SUB),
                   force=options.force)  # fmt: skip
        report.files = [main_file, sub_file]
        say(f"wrote {main_file} and {sub_file} (chmod 600)")
    free = free_bytes(options.dataset_root.expanduser())
    max_size = suggest_max_size_gb(free)
    if max_size < 15:
        say(
            f"disk: {free / GB:.0f} GB free; this camera's clips are capped at {max_size} GB so "
            f"the floor ({MIN_FREE_GB} GB) and the ring fit. Free space or move the dataset "
            "for more history"
        )
    report.command = collector_command(options, main_file, sub_file, max_size_gb=max_size)
    say("\ncollector (as a launchd job or by hand):\n  " + report.command)
    say(
        "\nserve.yaml, the camera's own detector as evidence (docs/camera-ai.md):\n"
        f"  understanding:\n    camera_ai:\n      cameras:\n        {options.name}:\n"
        f"          host: {options.host}\n          credentials_file: {options.credentials_file}\n"
        "          onboard_ai: false"
    )
    return report


def _free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free
