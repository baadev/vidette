"""Testing one camera before it is saved: can we log in, what does it send, one picture.

`test_stream` opens the RTSP stream once with ffprobe (codec, size, frame rate) and once
with ffmpeg (a single JPEG), each with a deadline. A failure comes back as a `code` a
person can act on (wrong password, RTSP switched off, wrong address), never as ffmpeg's
own text: that text can carry the URL, so it is scrubbed and only kept for the log.
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from vidette.collect.target import RtspTarget, TargetError
from vidette.ffmpeg import MediaToolError, binary, rotation_filter, run, scale_filter

logger = logging.getLogger(__name__)

PROBE_TIMEOUT_S = 12.0
SNAPSHOT_TIMEOUT_S = 15.0
SNAPSHOT_MAX_SIDE = 960
_SOCKET_TIMEOUT_US = "8000000"

# what went wrong, for the web app's copy (web/src/i18n.ts: camera.problem.<code>)
AUTH = "auth"  # the camera refused the login or password
NOT_FOUND = "path"  # it answers, but not at this stream address
REFUSED = "refused"  # nothing listens on the RTSP port: RTSP is off, or a wrong address
UNREACHABLE = "unreachable"  # no answer at all in time
NO_VIDEO = "no_video"  # connected, but no picture came
NO_FFMPEG = "no_ffmpeg"
BAD_ADDRESS = "address"
FAILED = "failed"


@dataclass(frozen=True)
class StreamTest:
    ok: bool
    code: str | None = None  # one of the constants above when not ok
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    snapshot: bytes | None = None  # JPEG, upright
    path: str | None = None  # the stream path that worked
    detail: str | None = None  # scrubbed tool output, for the server log only


_AUTH_RE = re.compile(r"(?<![\d.:])401(?![\d.])|unauthorized|authorization failed")
_PATH_RE = re.compile(r"(?<![\d.:])40[04](?![\d.])|stream not found|404 not found")
_GONE_RE = re.compile(r"timed out|no route to host|network is unreachable|host is down")


def classify(stderr: str) -> str:
    """ffmpeg's words as a code. The text carries addresses and ports, so numbers only
    count where they stand alone (a port 40401 is not a 401)."""
    text = stderr.lower()
    if "connection refused" in text:
        return REFUSED
    if _AUTH_RE.search(text):
        return AUTH
    if _PATH_RE.search(text):
        return NOT_FOUND
    if _GONE_RE.search(text):
        return UNREACHABLE
    if "invalid data" in text or "could not find codec parameters" in text:
        return NO_VIDEO
    return FAILED


def _fps(rate: str | None) -> float | None:
    if not rate or "/" not in rate:
        return None
    num, _, den = rate.partition("/")
    try:
        value = float(num) / float(den)
    except (ValueError, ZeroDivisionError):
        return None
    return round(value, 2) if 0 < value < 1000 else None


async def test_stream(url: str, *, rotation: int = 0) -> StreamTest:
    """One look at an RTSP stream: facts and a picture, or why not."""
    try:
        target = RtspTarget.parse(url, "the form")
    except TargetError:
        return StreamTest(ok=False, code=BAD_ADDRESS)
    try:
        ffprobe, ffmpeg = binary("ffprobe"), binary("ffmpeg")
    except MediaToolError as exc:
        return StreamTest(ok=False, code=NO_FFMPEG, detail=str(exc))
    rtsp = ["-rtsp_transport", "tcp", "-timeout", _SOCKET_TIMEOUT_US]
    try:
        rc, stdout, stderr = await run(
            [
                ffprobe, "-v", "error", *rtsp, "-print_format", "json",
                "-show_streams", "-select_streams", "v:0", url,
            ],
            timeout=PROBE_TIMEOUT_S,
        )  # fmt: skip
    except MediaToolError:
        return StreamTest(ok=False, code=UNREACHABLE)
    if rc != 0:
        detail = target.scrub(stderr.strip())[-300:]
        return StreamTest(ok=False, code=classify(stderr), detail=detail)
    try:
        streams = json.loads(stdout or b"{}").get("streams", [])
    except ValueError:
        streams = []
    if not streams:
        return StreamTest(ok=False, code=NO_VIDEO)
    video = streams[0]
    facts = {
        "codec": video.get("codec_name"),
        "width": video.get("width"),
        "height": video.get("height"),
        "fps": _fps(video.get("avg_frame_rate")) or _fps(video.get("r_frame_rate")),
    }
    turn = rotation_filter(rotation)
    filters = ",".join([*([] if turn is None else [turn]), scale_filter(SNAPSHOT_MAX_SIDE)])
    with tempfile.TemporaryDirectory(prefix="vidette-probe-") as tmp:
        out = Path(tmp) / "frame.jpg"
        try:
            rc, _, stderr = await run(
                [
                    ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *rtsp,
                    "-i", url, "-frames:v", "1", "-vf", filters, "-q:v", "4", str(out),
                ],
                timeout=SNAPSHOT_TIMEOUT_S,
            )  # fmt: skip
        except MediaToolError:
            return StreamTest(ok=False, code=NO_VIDEO, **facts)
        if rc != 0 or not out.is_file():
            detail = target.scrub(stderr.strip())[-300:]
            return StreamTest(ok=False, code=NO_VIDEO, detail=detail, **facts)
        snapshot = out.read_bytes()
    return StreamTest(ok=True, snapshot=snapshot, **facts)
