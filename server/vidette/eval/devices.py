"""Which camera recorded a clip, and how good its picture is (docs/label.md, Cameras).

A dataset says, once per camera, what hardware fed it and since when: `devices:` in
`labels.yaml`. Every entry gets its device from that by its camera and time, so a camera
swapped for a better one splits its clips into "before" and "after" without a list of
files:

    devices:
      porch:
        - {vendor: eufy, until: 2026-01-15T10:00:00Z}
        - {vendor: reolink, model: RLC-510A, since: 2026-01-15T10:00:00Z}
      yard:
        - {vendor: eufy, replaced: true}     # going to be swapped: kept, not reviewed

Picture quality is `weak` or `good`, said in the period (`quality:`) or known for the
vendor: cameras behind a Eufy base station wake late, stream at a low bitrate and are
`weak`. Anything else is `unknown` until someone says. A weak camera's clips are kept:
they are the case of a household with a poor camera, and `vidette eval --quality weak`
measures it on its own. `replaced` (or a period with `until`) marks hardware that is gone
or about to go: its clips stay in the set but are not offered for review (`vidette label
queue`, the bot's /label).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

Quality = Literal["weak", "good"]
QUALITIES = ("weak", "good", "unknown")  # what a filter can ask for
UNKNOWN = "unknown"

# Picture quality by vendor, when a period does not say. Only what is known first hand:
# battery cameras behind a Eufy HomeBase wake a second or more after the motion, stream
# about 1 Mbit/s and smear faces at a few metres.
VENDOR_QUALITY: dict[str, Quality] = {"eufy": "weak"}


def aware(at: datetime) -> datetime:
    """Naive times are read as UTC, as everywhere in a dataset (docs/eval.md)."""
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


class DevicePeriod(BaseModel):
    """The hardware behind one camera name for a while (`labels.yaml` `devices:`)."""

    model_config = ConfigDict(extra="forbid")

    vendor: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")  # eufy, reolink, hikvision, …
    model: str | None = Field(default=None, max_length=60)  # e.g. RLC-510A
    quality: Quality | None = None  # default: VENDOR_QUALITY, else unknown
    since: datetime | None = None  # from this moment (inclusive); none: from the start
    until: datetime | None = None  # up to this moment (exclusive); none: still there
    # Gone or about to go: its clips stay, but are not offered for review. A period with
    # `until` is replaced by definition.
    replaced: bool = False

    @model_validator(mode="after")
    def _order(self) -> DevicePeriod:
        if (
            self.since is not None
            and self.until is not None
            and aware(self.until) <= aware(self.since)
        ):
            raise ValueError("devices: `until` must be later than `since`")
        return self

    @property
    def picture(self) -> str:
        if self.quality is not None:
            return self.quality
        return VENDOR_QUALITY.get(self.vendor, UNKNOWN)

    @property
    def retired(self) -> bool:
        return self.replaced or self.until is not None

    def covers(self, at: datetime | None) -> bool:
        if at is None:  # an entry without a time: only an open-ended period can claim it
            return self.since is None and self.until is None
        moment = aware(at)
        if self.since is not None and moment < aware(self.since):
            return False
        return self.until is None or moment < aware(self.until)


Devices = Mapping[str, Sequence[DevicePeriod]]


@dataclass(frozen=True)
class Device:
    """What recorded one clip, as the dataset declares it."""

    camera: str
    vendor: str
    model: str | None
    quality: str  # weak | good | unknown
    retired: bool  # replaced, or about to be: not offered for review

    @property
    def name(self) -> str:
        return f"{self.vendor} {self.model}" if self.model else self.vendor

    def matches(self, wanted: str) -> bool:
        """`wanted` names this device: its vendor or its model, any case."""
        word = wanted.strip().lower()
        return bool(word) and (word == self.vendor or word == (self.model or "").lower())


def device_for(devices: Devices, camera: str, at: datetime | None) -> Device | None:
    """The device that recorded `camera` at `at`; None when the dataset does not say."""
    for period in devices.get(camera, ()):
        if period.covers(at):
            return Device(
                camera=camera,
                vendor=period.vendor,
                model=period.model,
                quality=period.picture,
                retired=period.retired,
            )
    return None


def check_periods(devices: Devices) -> list[str]:
    """Overlapping periods of one camera, said plainly (a clip must have one device)."""
    problems: list[str] = []
    floor = datetime.min.replace(tzinfo=UTC)
    ceiling = datetime.max.replace(tzinfo=UTC)
    for camera, periods in devices.items():
        spans = sorted(
            (
                aware(p.since) if p.since else floor,
                aware(p.until) if p.until else ceiling,
                index,
            )
            for index, p in enumerate(periods)
        )
        for (_s1, end, first), (start, _e2, second) in pairwise(spans):
            if start < end:
                problems.append(
                    f"devices.{camera}: periods {first + 1} and {second + 1} overlap; give "
                    "the older one an `until` equal to the newer one's `since`"
                )
    return problems


@dataclass(frozen=True)
class DeviceFilter:
    """Which clips a queue or an eval keeps, by the device that recorded them."""

    quality: frozenset[str] = frozenset()  # weak / good / unknown; empty: any
    devices: tuple[str, ...] = ()  # vendor or model names; empty: any
    retired: bool = True  # clips of replaced hardware too

    @classmethod
    def of(
        cls,
        quality: Iterable[str] | None = None,
        devices: Iterable[str] | None = None,
        *,
        retired: bool = True,
    ) -> DeviceFilter:
        wanted = frozenset(q.strip().lower() for q in quality or () if q.strip())
        unknown = sorted(wanted - set(QUALITIES))
        if unknown:
            raise ValueError(
                f"camera quality {', '.join(unknown)}: use {', '.join(QUALITIES)}"
            )
        names = tuple(d.strip().lower() for d in devices or () if d.strip())
        return cls(quality=wanted, devices=names, retired=retired)

    @property
    def is_open(self) -> bool:
        return not self.quality and not self.devices and self.retired

    def admits(self, device: Device | None) -> bool:
        if not self.retired and device is not None and device.retired:
            return False
        if self.quality and (device.quality if device else UNKNOWN) not in self.quality:
            return False
        return not self.devices or (
            device is not None and any(device.matches(word) for word in self.devices)
        )

    def describe(self) -> str:
        """For a report's header: "quality good, device reolink, no replaced cameras"."""
        parts = []
        if self.quality:
            parts.append("quality " + "/".join(sorted(self.quality)))
        if self.devices:
            parts.append("device " + "/".join(self.devices))
        if not self.retired:
            parts.append("no replaced cameras")
        return ", ".join(parts) or "all cameras"


def parse_devices(raw: object) -> dict[str, list[DevicePeriod]]:
    """`devices:` as written in labels.yaml; ValueError with the camera when invalid."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("devices: a mapping of camera → list of periods")
    found: dict[str, list[DevicePeriod]] = {}
    for camera, periods in raw.items():
        items = periods if isinstance(periods, list) else [periods]
        try:
            found[str(camera)] = [DevicePeriod.model_validate(p) for p in items]
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first["loc"])
            raise ValueError(f"devices.{camera}: {where}: {first['msg']}") from None
    return found


def read_devices(root: Path) -> dict[str, list[DevicePeriod]]:
    """A dataset's declared devices without loading (or validating) its entries: for
    tools that only need to know what recorded a clip. Empty when there is nothing or
    it cannot be read."""
    try:
        raw: Any = yaml.safe_load((root / "labels.yaml").read_text(encoding="utf-8"))
        return parse_devices((raw or {}).get("devices") if isinstance(raw, dict) else None)
    except (OSError, yaml.YAMLError, ValueError):
        return {}


def clip_device(clip: Path | str | None, camera: str, at: datetime | None) -> Device | None:
    """The device of a clip at `<dataset>/clips/<id>.mp4` (or `.early/`), by its dataset's
    declaration; None outside a dataset folder or when the dataset does not say."""
    if clip is None:
        return None
    path = Path(clip)
    if path.parent.name not in ("clips", ".early"):
        return None
    return device_for(read_devices(path.parent.parent), camera, at)


def render_devices(devices: Devices) -> str:
    """The `devices:` block as labels.yaml holds it (house style: one flow map per
    period). Times keep their offset."""

    def value(v: object) -> str:
        if isinstance(v, datetime):
            return v.isoformat(timespec="seconds")
        if isinstance(v, bool):
            return "true" if v else "false"
        text = str(v)
        plain = text.replace("-", "").replace("_", "").replace(".", "").isalnum()
        return text if plain and text.lower() not in ("true", "false", "null", "yes", "no") else (
            '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
        )

    lines = ["devices:"]
    for camera, periods in devices.items():
        lines.append(f"  {camera}:")
        for period in periods:
            data = period.model_dump(exclude_none=True, exclude_defaults=True)
            data.setdefault("vendor", period.vendor)
            order = ["vendor", "model", "quality", "since", "until", "replaced"]
            body = ", ".join(f"{key}: {value(data[key])}" for key in order if key in data)
            lines.append(f"    - {{{body}}}")
    return "\n".join(lines) + "\n"
