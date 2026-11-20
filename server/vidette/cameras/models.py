"""What a camera added from the web app is, and how its address is built.

A managed camera is a row in `managed_cameras` (its settings as JSON) plus one private
file with its RTSP URL. The URL carries the camera's login and password, so it never
enters the database, a log line or an API answer: the row keeps only the host, and
everything else reads the file the same way `vidette collect --url-file` does.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, Field, field_validator

from vidette.ffmpeg import ROTATIONS

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,31}$")
SECRETS_DIR = ".secrets"  # under the cameras dir, 0700; one `<id>.rtsp-url` per camera
LOGS_DIR = "logs"

# Russian letters to Latin for ids made from a name typed in the app ("Двор" → "dvor").
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}  # fmt: skip


def slug(name: str) -> str:
    """A camera id from a name a person typed: lowercase Latin, digits and `_`."""
    text = "".join(_TRANSLIT.get(ch, ch) for ch in name.strip().lower())
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")[:32].strip("_")
    return text or "camera"


def free_id(name: str, taken: set[str]) -> str:
    base = slug(name)
    if base not in taken:
        return base
    for n in range(2, 1000):
        candidate = f"{base[:28]}_{n}"
        if candidate not in taken:
            return candidate
    raise ValueError("too many cameras with this name")


class Vendor(BaseModel):
    id: str
    label: str
    paths: tuple[str, ...]  # main stream first
    # where the person switches RTSP on when the camera refuses the connection
    rtsp_hint: str | None = None


VENDORS: tuple[Vendor, ...] = (
    Vendor(
        id="reolink",
        label="Reolink",
        paths=("/h264Preview_01_main", "/h265Preview_01_main"),
        rtsp_hint="reolink",
    ),
    Vendor(id="hikvision", label="Hikvision", paths=("/Streams/Channels/101",)),
    Vendor(
        id="dahua",
        label="Dahua / Amcrest",
        paths=("/cam/realmonitor?channel=1&subtype=0",),
    ),
    Vendor(id="tapo", label="TP-Link Tapo", paths=("/stream1",), rtsp_hint="tapo"),
    Vendor(id="other", label="Other", paths=()),
)
_BY_ID = {vendor.id: vendor for vendor in VENDORS}
# Tried in this order when the vendor is not known.
COMMON_PATHS: tuple[str, ...] = (
    "/h264Preview_01_main",
    "/Streams/Channels/101",
    "/cam/realmonitor?channel=1&subtype=0",
    "/stream1",
    "/live",
    "/",
)


def candidate_paths(vendor: str | None, path: str | None) -> list[str]:
    """Stream paths worth trying, the likeliest first; a path the person gave wins."""
    if path:
        return [path if path.startswith("/") else f"/{path}"]
    known = _BY_ID.get(vendor or "")
    first = list(known.paths) if known is not None else []
    return [*first, *(p for p in COMMON_PATHS if p not in first)]


def rtsp_url(host: str, port: int, path: str, username: str = "", password: str = "") -> str:
    auth = ""
    if username:
        auth = quote(username, safe="")
        if password:
            auth += ":" + quote(password, safe="")
        auth += "@"
    return f"rtsp://{auth}{host}:{port}{path}"


def split_url(url: str) -> tuple[str, int, str]:
    """(host, port, path) of a full RTSP URL a person pasted; ValueError when it is not one."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("rtsp", "rtsps") or not parts.hostname:
        raise ValueError("the address must start with rtsp://")
    path = parts.path or "/"
    if parts.query:
        path += f"?{parts.query}"
    return parts.hostname, parts.port or 554, path


class ManagedCamera(BaseModel):
    """One camera's settings as stored (never its login or password)."""

    id: str
    name: str = Field(min_length=1, max_length=60)
    host: str
    port: int = Field(default=554, ge=1, le=65535)
    vendor: str | None = None
    enabled: bool = True
    # continuous: the camera streams all the time, clips are cut around motion;
    # wake: a battery camera that only answers while it is awake.
    mode: Literal["continuous", "wake"] = "continuous"
    rotate: int = 0
    created_at: float = 0.0
    updated_at: float = 0.0

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not ID_RE.match(value):
            raise ValueError("a camera id is lowercase Latin letters, digits and '_'")
        return value

    @field_validator("rotate")
    @classmethod
    def _rotate(cls, value: int) -> int:
        if value not in ROTATIONS:
            raise ValueError(f"rotate is one of {ROTATIONS}")
        return value


def dataset_dir(root: Path, camera_id: str) -> Path:
    return root / camera_id


def url_file(root: Path, camera_id: str) -> Path:
    return root / SECRETS_DIR / f"{camera_id}.rtsp-url"


def log_file(root: Path, camera_id: str) -> Path:
    return root / LOGS_DIR / f"{camera_id}.log"
