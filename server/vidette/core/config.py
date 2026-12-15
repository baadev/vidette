"""Configuration schema and loader.

This module *is* the configuration reference: `docs/configuration.md` mirrors it, and a test
keeps `deploy/config.example.yaml` valid against it. Two honesty rules are enforced here:

- secrets never live in YAML — `${VAR}` references are interpolated strictly (unset = error);
- configured-but-not-yet-implemented features produce explicit warnings with their milestone,
  so the config never silently lies about what will happen (see `designed_feature_warnings`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)


class ConfigError(Exception):
    """Configuration cannot be loaded; the message says what to fix."""


# --- building blocks -------------------------------------------------------------------------


class StrictModel(BaseModel):
    """Reject unknown keys: a typo in the config must be an error, not a silent no-op."""

    model_config = ConfigDict(extra="forbid")


class AuthMode(StrEnum):
    builtin = "builtin"
    none = "none"


class AuthConfig(StrictModel):
    mode: AuthMode = AuthMode.builtin


class ServerConfig(StrictModel):
    host: str = "0.0.0.0"  # container default; exposure guidance in security-model.md
    port: int = Field(default=8642, ge=1, le=65535)
    base_url: str | None = None
    auth: AuthConfig = AuthConfig()


class StorageConfig(StrictModel):
    # Vidette records nothing (ADR-0009): media_dir only caches what it fetched from
    # Frigate for its own events (snapshots, judged frames, clips on demand).
    media_dir: Path = Path("/media/vidette")
    database: Path = Path("/config/vidette.db")


# Frigate camera names are its config keys: letters, digits, '_' and '-'.
_FRIGATE_CAMERA_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _check_camera_names(names: list[str], where: str) -> None:
    for name in names:
        if not _FRIGATE_CAMERA_RE.match(name):
            raise ValueError(
                f"{where}: camera '{name}' is not a valid Frigate camera name; use the "
                "camera's key from Frigate's config (letters, digits, '_' and '-'), not its "
                "friendly_name"
            )


class FrigateMqttConfig(StrictModel):
    """The broker Frigate publishes to (Frigate's own `mqtt:` section)."""

    host: str
    port: int = Field(default=1883, ge=1, le=65535)
    username: str | None = None
    password: str | None = None  # reference it as ${FRIGATE_MQTT_PASSWORD}
    topic_prefix: str = "frigate"  # Frigate's mqtt.topic_prefix


class Severity(StrEnum):
    alert = "alert"
    detection = "detection"


class FrigateConfig(StrictModel):
    """Where Vidette reads incidents from (docs/frigate.md).

    `url` is Frigate's HTTP API base, normally the internal unauthenticated port on the
    compose network (`http://frigate:5000`). The authenticated port (8971) is not supported
    yet.
    """

    url: str
    mqtt: FrigateMqttConfig
    cameras: list[str] | Literal["all"] = "all"
    # Review severities that become incidents. Frigate marks a review `alert` when its
    # alert rules match (by default person/car in any zone) and `detection` otherwise.
    severities: list[Severity] = Field(
        default_factory=lambda: [Severity.alert, Severity.detection], min_length=1
    )
    # Also subscribe to <prefix>/events (per tracked object: zones, stationary, scores).
    tracked_objects: bool = True

    @model_validator(mode="after")
    def _check(self) -> FrigateConfig:
        if not self.url.startswith(("http://", "https://")):
            raise ValueError(
                f"frigate.url '{self.url}' must start with http:// or https://, e.g. "
                "http://frigate:5000"
            )
        self.url = self.url.rstrip("/")
        if self.cameras != "all":
            _check_camera_names(self.cameras, "frigate.cameras")
        return self


def _local_minutes(value: str | None) -> int | None:
    """ "21:00" as minutes after local midnight; None when empty or not a time."""
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", (value or "").strip())
    return None if match is None else int(match.group(1)) * 60 + int(match.group(2))


def _duration(value: str, where: str) -> float:
    from vidette.units import parse_duration

    try:
        return parse_duration(value)
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from None


class ClipFolderConfig(StrictModel):
    """A folder of finished clips, read as incidents without Frigate (ADR-0010).

    For cameras that cannot feed Frigate: a `vidette collect` dataset, or a folder a
    camera uploads its motion clips to (FTP, SMB). One clip becomes one incident; a
    `vidette collect` JSON sidecar next to it supplies the camera, times and key frames.
    """

    path: Path
    camera: str = "camera"  # event camera name when a clip has no sidecar
    poll_every: str = "10s"
    settle: str = "5s"  # a file must be unchanged this long (uploads in progress)
    backfill: bool = False  # also turn clips that were there before the first start

    @model_validator(mode="after")
    def _check(self) -> ClipFolderConfig:
        _check_camera_names([self.camera], "clip_folders.camera")
        if _duration(self.poll_every, "clip_folders.poll_every") < 1:
            raise ValueError("clip_folders.poll_every must be at least 1s")
        _duration(self.settle, "clip_folders.settle")
        return self

    @property
    def poll_every_s(self) -> float:
        return _duration(self.poll_every, "poll_every")

    @property
    def settle_s(self) -> float:
        return _duration(self.settle, "settle")


class VlmBackend(StrEnum):
    """Which model judges: none, the local one, or the cloud one (the user chooses)."""

    none = "none"
    local = "local"
    cloud = "cloud"


class CloudPreset(StrEnum):
    openai = "openai"
    gemini = "gemini"  # Google Gemini's OpenAI-compatible endpoint
    openrouter = "openrouter"
    anthropic = "anthropic"  # Claude, through Anthropic's own SDK (`vidette[anthropic]`)
    custom = "custom"  # any other OpenAI-compatible API: set base_url


@dataclass(frozen=True)
class PresetDefaults:
    base_url: str
    model: str
    vendor: str  # who receives the frames, for the privacy line in the UI
    token_param: str = "max_tokens"  # OpenAI's newer models want max_completion_tokens
    api: Literal["openai", "anthropic"] = "openai"  # which client speaks to it


OLLAMA_URL = "http://localhost:11434/v1"

# Model names are suggestions that existed when this was written; check your provider's
# current list. Prices are never defaulted: a cost of $0 is printed as "price not set".
CLOUD_PRESETS: dict[CloudPreset, PresetDefaults] = {
    CloudPreset.openai: PresetDefaults(
        "https://api.openai.com/v1", "gpt-4.1-mini", "OpenAI", "max_completion_tokens"
    ),
    CloudPreset.gemini: PresetDefaults(
        "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash", "Google"
    ),
    CloudPreset.openrouter: PresetDefaults(
        "https://openrouter.ai/api/v1", "google/gemini-2.5-flash", "OpenRouter"
    ),
    CloudPreset.anthropic: PresetDefaults(
        "https://api.anthropic.com", "claude-haiku-5-5", "Anthropic", api="anthropic"
    ),
}
# The anthropic preset's defaults where they differ from the other presets': room for the
# model's thinking in the answer cap, a shorter timeout (the SDK retries), little thinking.
ANTHROPIC_DEFAULTS: dict[str, object] = {
    "max_output_tokens": 2048,
    "timeout_s": 30.0,
    "effort": "low",
}
ANTHROPIC_KEY_ENV = "ANTHROPIC_API_KEY"
# `on_budget: ask` (ADR-0028): past the cap the bot asks; at this many times the cap the
# cloud stops until midnight whatever the answer, so a question nobody reads costs at most
# this much.
ASK_HARD_STOP_TIMES = 3


class VlmPrices(StrictModel):
    """What one call costs, to report money next to accuracy. All default to 0."""

    usd_per_mtok_in: float = Field(default=0.0, ge=0)  # per million input tokens
    usd_per_mtok_out: float = Field(default=0.0, ge=0)
    usd_per_image: float = Field(default=0.0, ge=0)  # for APIs that bill per image
    usd_per_call: float = Field(default=0.0, ge=0)
    # Prompt caching (the anthropic preset): input read from or written to the cache.
    # 0: priced as ordinary input; on Anthropic reads cost less and writes a quarter more
    # than that, so set both for exact reports.
    usd_per_mtok_cache_read: float = Field(default=0.0, ge=0)
    usd_per_mtok_cache_write: float = Field(default=0.0, ge=0)

    @property
    def is_set(self) -> bool:
        return any(
            (self.usd_per_mtok_in, self.usd_per_mtok_out, self.usd_per_image, self.usd_per_call)
        )


class LocalVlmConfig(StrictModel):
    """An OpenAI-compatible server on your own hardware; Ollama by default."""

    base_url: str = OLLAMA_URL  # in Docker: http://host.docker.internal:11434/v1
    model: str = "qwen2.5vl:7b"
    api_key: str | None = None  # Ollama needs none; llama.cpp/vLLM may
    timeout_s: float = Field(default=120.0, gt=0)  # CPU inference with 4 images is slow
    max_calls_per_day: int = Field(default=2000, ge=1)
    max_calls_per_minute: int = Field(default=20, ge=1)
    max_output_tokens: int = Field(default=400, ge=50)
    max_image_side: int = Field(default=768, ge=128, le=2048)
    prices: VlmPrices = VlmPrices()

    @model_validator(mode="after")
    def _check(self) -> LocalVlmConfig:
        _check_http_url(self.base_url, "understanding.vlm.local.base_url")
        self.base_url = self.base_url.rstrip("/")
        return self


class CloudVlmConfig(StrictModel):
    """A hosted API: OpenAI-compatible, or Anthropic's (`preset: anthropic`). Choosing it
    sends camera frames to that vendor."""

    preset: CloudPreset = CloudPreset.openai
    base_url: str | None = None  # default from the preset; required for custom
    model: str | None = None  # default from the preset
    # ${OPENAI_API_KEY}, ${GEMINI_API_KEY}, ${OPENROUTER_API_KEY}; never a literal. Required
    # for every preset but anthropic, which also reads `api_key_file` or $ANTHROPIC_API_KEY
    # when it calls, so a key that is missing makes the judge fall back, not the start fail.
    api_key: str | None = None
    api_key_file: Path | None = None  # anthropic: a file holding only the key (chmod 600)
    timeout_s: float = Field(default=45.0, gt=0)
    max_calls_per_day: int = Field(default=200, ge=1)
    max_calls_per_minute: int = Field(default=10, ge=1)
    max_usd_per_day: float | None = Field(default=None, gt=0)  # a stop, from prices
    # What crossing `max_usd_per_day` does (docs/cloud-judge.md, ADR-0028): `stop`, the
    # cloud is not called again until midnight; `ask`, it keeps judging and the bot asks the
    # owner once a day whether to go on or switch the paid model off, with a hard stop at
    # ASK_HARD_STOP_TIMES the cap. Without a Telegram bot to ask, `ask` works as `stop`.
    on_budget: Literal["stop", "ask"] = "stop"
    max_output_tokens: int = Field(default=400, ge=50)
    max_image_side: int = Field(default=768, ge=128, le=2048)
    # anthropic: how much the model may think before it answers (low | medium | high |
    # xhigh | max), and how many times the SDK retries a timeout, a 429 or a 5xx
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    max_retries: int = Field(default=2, ge=0, le=5)
    prices: VlmPrices = VlmPrices()
    # Opt-in (docs/cloud-judge.md, ADR-0029): the judge is told the names of the people
    # enrolled in people.dir and shown up to `reference_faces` of their reference face
    # crops each (6 in all) with every clip it judges. Off: no name, no face ever goes.
    share_identities: bool = False
    reference_faces: int = Field(default=2, ge=0, le=2)

    @model_validator(mode="after")
    def _check(self) -> CloudVlmConfig:
        if self.preset is CloudPreset.custom and not self.base_url:
            raise ValueError("understanding.vlm.cloud: preset custom requires base_url")
        if self.base_url is not None:
            _check_http_url(self.base_url, "understanding.vlm.cloud.base_url")
            self.base_url = self.base_url.rstrip("/")
        if self.api_key is not None and not self.api_key.strip():
            raise ValueError("understanding.vlm.cloud.api_key is empty")
        if self.on_budget == "ask" and self.max_usd_per_day is None:
            raise ValueError(
                "understanding.vlm.cloud.on_budget is ask but max_usd_per_day is not set: "
                "there is no amount to ask about; set max_usd_per_day (docs/cloud-judge.md)"
            )
        if self.preset is CloudPreset.anthropic:
            for key, value in ANTHROPIC_DEFAULTS.items():
                if key not in self.model_fields_set:
                    setattr(self, key, value)
            if self.api_key_file is not None:
                self.api_key_file = self.api_key_file.expanduser()
            return self
        if self.api_key is None:
            raise ValueError(
                f"understanding.vlm.cloud.api_key is required for preset {self.preset.value}: "
                "a ${VAR} reference to your key (docs/vlm.md)"
            )
        if self.api_key_file is not None:
            raise ValueError(
                "understanding.vlm.cloud.api_key_file is read by the anthropic preset only; "
                "use api_key: ${VAR} for this one"
            )
        if self.effort is not None:
            raise ValueError("understanding.vlm.cloud.effort is for the anthropic preset only")
        return self

    @property
    def api(self) -> Literal["openai", "anthropic"]:
        if self.preset is CloudPreset.custom:
            return "openai"
        return CLOUD_PRESETS[self.preset].api

    @property
    def resolved_base_url(self) -> str:
        if self.base_url:
            return self.base_url
        return CLOUD_PRESETS[self.preset].base_url

    @property
    def resolved_model(self) -> str:
        if self.model:
            return self.model
        if self.preset is CloudPreset.custom:
            raise ValueError("understanding.vlm.cloud: preset custom requires model")
        return CLOUD_PRESETS[self.preset].model

    @property
    def vendor(self) -> str:
        if self.preset is CloudPreset.custom:
            return "a custom provider"
        return CLOUD_PRESETS[self.preset].vendor

    @property
    def token_param(self) -> str:
        if self.preset is CloudPreset.custom:
            return "max_tokens"
        return CLOUD_PRESETS[self.preset].token_param


def _check_http_url(url: str, where: str) -> None:
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"{where} '{url}' must start with http:// or https://")


class VlmConfig(StrictModel):
    """The VLM judge (docs/vlm.md): one OpenAI-compatible client, two backends.

    `backend` is the default choice; the System page can switch it, and that choice is
    stored in the database and wins until changed again.
    """

    backend: VlmBackend = VlmBackend.none
    frames_per_call: int = Field(default=4, ge=1, le=8)
    # The language of the judge's one-line description (what notifications quote); the
    # rest of the prompt stays English. None: the model's default, English.
    language: str | None = Field(default=None, max_length=40)
    local: LocalVlmConfig = LocalVlmConfig()
    cloud: CloudVlmConfig | None = None

    @model_validator(mode="before")
    @classmethod
    def _v01_keys(cls, data: object) -> object:
        if isinstance(data, dict) and ("provider" in data or "send" in data):
            raise ValueError(
                "understanding.vlm.provider/send were replaced in v0.2: use backend: "
                "none | local | cloud, with a local: (Ollama) and/or cloud: section "
                "(docs/vlm.md)"
            )
        return data

    @model_validator(mode="after")
    def _check(self) -> VlmConfig:
        if self.backend is VlmBackend.cloud and self.cloud is None:
            raise ValueError(
                "understanding.vlm.backend is cloud but there is no cloud: section; add one "
                "with preset, model and api_key (docs/vlm.md)"
            )
        if self.cloud is not None:
            self.cloud.resolved_model  # noqa: B018 - raises for custom without a model
        return self


BOT_LANGUAGE_NAMES: dict[str, str] = {"en": "English", "ru": "Russian"}
_WINDOW_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")


def window_minutes(window: str, where: str) -> tuple[int, int]:
    """A local-time window "22:00-07:00" as (start, end) minutes of the day; it may wrap
    midnight. Raises ValueError naming `where` for anything else."""
    match = _WINDOW_RE.match(window)
    if match is None:
        raise ValueError(f"{where} '{window}' must look like 22:00-07:00 (local time)")
    h1, m1, h2, m2 = (int(g) for g in match.groups())
    return h1 * 60 + m1, h2 * 60 + m2


def in_window(window: tuple[int, int], minute_of_day: int) -> bool:
    """Whether a minute of the day falls in a window; equal ends mean the whole day."""
    start, end = window
    if start == end:
        return True
    if start < end:
        return start <= minute_of_day < end
    return minute_of_day >= start or minute_of_day < end


class DeepConfig(StrictModel):
    """Deep analysis (docs/deep.md, ADR-0019): a slower second look at the day's clips
    with people or vehicles, on the judge's own endpoint, one request at a time, never
    replacing the live verdict. Disagreements go to the next labelling batch; the evening
    digest uses its descriptions."""

    enabled: bool = False
    backend: Literal["local", "cloud"] = "local"  # which understanding.vlm endpoint
    window: str = "01:00-07:00"  # local time; may wrap midnight ("22:00-06:00")
    # Outside the window, "trickle": every moment the slot is free (live calls take it back
    # at once), and when no clip finished for `trickle_every`, one clip as a turn of its own
    # that live calls wait for; "off": nothing outside the window.
    outside_window: Literal["trickle", "off"] = "trickle"
    trickle_every: str = "30m"
    max_clips_per_day: int | None = Field(default=None, ge=1)  # a safety valve; none: no cap
    lookback: str = "36h"  # events this recent are considered
    frames: int = Field(default=8, ge=1, le=24)  # per clip, shown `frames_per_call` at a time
    frames_per_call: int | None = Field(default=None, ge=1, le=8)  # default: the judge's
    max_output_tokens: int = Field(default=600, ge=100, le=8000)
    language: str | None = Field(default=None, max_length=40)  # default: the judge's
    include_unjudged: bool = True  # events the live judge never reached (lowest priority)
    min_confidence: float = Field(default=0.6, ge=0.0, le=1.0)  # below: uncertain
    # Before every request, ask the server's /slots (llama.cpp) and send only when at least
    # this many slots are idle; `ignore` for servers without it (Ollama, cloud).
    slots: Literal["check", "ignore"] = "check"
    min_idle_slots: int = Field(default=1, ge=1, le=64)
    max_attempts: int = Field(default=3, ge=1, le=10)
    label_disputes: bool = True  # disputed and uncertain clips become review drafts

    @model_validator(mode="after")
    def _check(self) -> DeepConfig:
        if not _WINDOW_RE.match(self.window):
            raise ValueError(
                f"understanding.deep.window '{self.window}' must look like 01:00-07:00"
            )
        _duration(self.trickle_every, "understanding.deep.trickle_every")
        if _duration(self.lookback, "understanding.deep.lookback") < 3600:
            raise ValueError("understanding.deep.lookback must be at least 1h")
        return self

    @property
    def window_minutes(self) -> tuple[int, int]:
        match = _WINDOW_RE.match(self.window)
        assert match is not None
        h1, m1, h2, m2 = (int(g) for g in match.groups())
        return h1 * 60 + m1, h2 * 60 + m2

    def in_window(self, minute_of_day: int) -> bool:
        start, end = self.window_minutes
        if start == end:
            return True
        if start < end:
            return start <= minute_of_day < end
        return minute_of_day >= start or minute_of_day < end

    @property
    def trickle_every_s(self) -> float:
        return _duration(self.trickle_every, "trickle_every")

    @property
    def lookback_s(self) -> float:
        return _duration(self.lookback, "lookback")


class TriageConfig(StrictModel):
    """The pre-filter in front of the live judge (docs/prefilter.md, ADR-0021): a look at
    every clip with an object detector and the clip's own motion facts, before it waits
    for the model. `now`: judged first, newest first (people, moving vehicles, anything
    the detector half-saw); `later`: judged only when the model's slot is idle, dropped
    from the live queue after `later_max_age` (deep analysis may still take it); `skip`:
    never judged, with the reason kept on the event. A clip is skipped only after the
    detector looked at it and found nobody; without a detector nothing is skipped."""

    enabled: bool = False
    detector: Literal["yolox", "none"] = "yolox"  # none: order by motion only, never skip
    models_dir: Path | None = None  # default: people.models_dir, else ~/.cache/vidette/models
    frames: int = Field(default=8, ge=2, le=16)  # where the picture changed, per clip
    key_frames: bool = True  # also the collector's key frames (on disk, nothing to decode)
    threads: int = Field(default=2, ge=1, le=16)  # CPU threads for the detector
    skip: bool = True  # false: only the order (now / later), nothing skipped
    vehicles: Literal["now", "later"] = "now"  # a vehicle that moves, nobody seen
    later_max_age: str = "10m"  # a later clip waits this long for an idle slot
    usual_movement: bool = True  # learn where things always move (a tree, an awning)
    # Detector scores (0..1): a person from `person`; from `possible_person` it still
    # counts as unclear (judged now); vehicles and animals from their own.
    person: float = Field(default=0.35, ge=0.05, le=0.95)
    possible_person: float = Field(default=0.2, ge=0.05, le=0.95)
    vehicle: float = Field(default=0.45, ge=0.05, le=0.95)
    animal: float = Field(default=0.35, ge=0.05, le=0.95)

    @model_validator(mode="after")
    def _check(self) -> TriageConfig:
        if _duration(self.later_max_age, "understanding.triage.later_max_age") < 30:
            raise ValueError("understanding.triage.later_max_age must be at least 30s")
        if self.possible_person > self.person:
            raise ValueError("understanding.triage.possible_person must not be above person")
        if self.models_dir is not None:
            self.models_dir = self.models_dir.expanduser()
        return self

    @property
    def later_max_age_s(self) -> float:
        return _duration(self.later_max_age, "later_max_age")


class WindowsConfig(StrictModel):
    """A long clip with a person is judged in windows around the person (ADR-0022,
    vidette.verdicts.windows): the detector's track says where they are; each window is
    one judge call; one that wakes for anyone decides. Needs the pre-filter's detector."""

    enabled: bool = True
    long_clip: str = "30s"  # longer clips are judged in windows
    window: str = "20s"  # one window covers at most this much of the person's presence
    # windows around the person per clip, at most; the frames chosen as without windows
    # are judged too, so a clip costs up to max_windows + 1 calls (3 while other clips
    # with people wait)
    max_windows: int = Field(default=3, ge=1, le=6)
    track_every: str = "1s"  # the detector looks at a frame this often

    @model_validator(mode="after")
    def _check(self) -> WindowsConfig:
        for key in ("long_clip", "window", "track_every"):
            if _duration(getattr(self, key), f"understanding.windows.{key}") <= 0:
                raise ValueError(f"understanding.windows.{key} must be more than 0")
        return self

    def seconds(self, key: Literal["long_clip", "window", "track_every"]) -> float:
        return _duration(getattr(self, key), key)


class CameraAiCamera(StrictModel):
    """One camera whose own detector Vidette asks (docs/camera-ai.md). Listed, it is asked
    and what it said is kept on its events; `onboard_ai: true` also lets it change what
    is judged (ADR-0024). Credentials come from a KEY=VALUE file, never from here."""

    kind: Literal["reolink"] = "reolink"
    host: str  # the camera's address on the LAN
    port: int | None = Field(default=None, ge=1, le=65535)
    https: bool = True
    verify_tls: bool = False  # cameras ship self-signed certificates
    channel: int = Field(default=0, ge=0)
    credentials_file: Path  # chmod 600, with the two keys below
    username_key: str = "REOLINK_USER"
    password_key: str = "REOLINK_PASS"
    onboard_ai: bool = False  # true: its detector changes what is judged; false: only kept

    @model_validator(mode="after")
    def _check(self) -> CameraAiCamera:
        if not self.host or "/" in self.host or "@" in self.host:
            raise ValueError("camera_ai host: an address or name only (no scheme, no user)")
        self.credentials_file = self.credentials_file.expanduser()
        return self


class CameraAiConfig(StrictModel):
    """The cameras' own detectors as evidence (docs/camera-ai.md, ADR-0024)."""

    cameras: dict[str, CameraAiCamera] = Field(default_factory=dict)
    poll_every: str = "1s"  # how often each camera is asked
    keep: str = "15m"  # how much of its answers is kept for clips that arrive late
    pad: str = "3s"  # answers this long before and after a clip count for it
    # A clip the camera saw only an animal in is not judged when the pre-filter's best
    # person score stays below this (with onboard_ai: true)
    animal_max_person: float = Field(default=0.35, ge=0.05, le=0.95)

    @model_validator(mode="after")
    def _check(self) -> CameraAiConfig:
        _check_camera_names(list(self.cameras), "understanding.camera_ai.cameras")
        if _duration(self.poll_every, "understanding.camera_ai.poll_every") < 0.2:
            raise ValueError("understanding.camera_ai.poll_every must be at least 0.2s")
        if _duration(self.keep, "understanding.camera_ai.keep") < 60:
            raise ValueError("understanding.camera_ai.keep must be at least 1m")
        _duration(self.pad, "understanding.camera_ai.pad")
        return self

    @property
    def poll_every_s(self) -> float:
        return _duration(self.poll_every, "poll_every")

    @property
    def keep_s(self) -> float:
        return _duration(self.keep, "keep")

    @property
    def pad_s(self) -> float:
        return _duration(self.pad, "pad")


# The pre-filter's reasons for judging a clip first (vidette.triage.rules, cameraai):
# the ones `understanding.judge.candidates` may name.
NOW_REASONS = frozenset(
    {"person", "possible_person", "light_motion", "camera_person", "vehicle", "incident",
     "unchecked"}
)  # fmt: skip


JudgeMode = Literal["local", "cloud", "compare"]
Decides = Literal["either", "cloud", "local"]
# `understanding.judge` keys of ADR-0026 replaced by ADR-0027, and what to write instead
_RENAMED_JUDGE_KEYS = {
    "cloud_for": "mode (cloud_for: candidates → mode: cloud; none → mode: local)",
    "escalate": "decides (escalate: true → decides: cloud; false → decides: either)",
}


class SecondLookConfig(StrictModel):
    """A stronger cloud model looks again at an alert of a whole clip before it goes out
    (ADR-0042): `frames` frames chosen where the picture changed over the whole clip, the
    same policy. Its "not an alert", at least `veto_at` sure, stops the alert (the event is
    dismissed with its words); its alert keeps the first judge's scenario and level and
    lends the alert its description. An early window is never looked at again (its clip
    is). It uses understanding.vlm.cloud's key, limits and budget, with its own prices."""

    model: str = Field(min_length=1)  # e.g. claude-sonnet-5-5
    frames: int = Field(default=8, ge=2, le=16)
    veto_at: float = Field(default=0.8, ge=0.5, le=1.0)
    prices: VlmPrices = Field(default_factory=VlmPrices)


class JudgeRouteConfig(StrictModel):
    """Who judges which clip while the local model is the judge, and who decides when
    two judges disagree (docs/cloud-judge.md, ADR-0026, ADR-0027).

    `mode`: `local`, every clip goes to the local model and nothing to a cloud; `cloud`,
    a clip the pre-filter judges first for one of `candidates` (a person, by default) goes
    to understanding.vlm.cloud, every other clip to the local model; `compare`, both judge
    every candidate (the local model in its own time: the cloud's verdict never waits for
    it). In `cloud` and `compare` a local alert on any other clip is checked by the cloud.

    `decides`, when both judged and they disagree: `either`, an alert from either one goes
    out and the alert shows both opinions (nobody silences the other); `cloud` or `local`,
    that judge's verdict stands (its "no" stops the other's alert), unless it gave none.
    When the cloud cannot answer (no key, no network, its budget spent, an error), the
    local model judges instead and the log says so: a clip is never left unjudged."""

    mode: JudgeMode = "local"
    decides: Decides = "either"
    candidates: list[str] = Field(
        default_factory=lambda: ["person", "possible_person", "light_motion", "camera_person"]
    )
    second_look: SecondLookConfig | None = None  # ADR-0042: off unless set

    @model_validator(mode="before")
    @classmethod
    def _renamed(cls, data: Any) -> Any:
        if isinstance(data, dict):
            old = sorted(set(data) & set(_RENAMED_JUDGE_KEYS))
            if old:
                hints = "; ".join(f"{key} became {_RENAMED_JUDGE_KEYS[key]}" for key in old)
                raise ValueError(f"understanding.judge: {hints} (ADR-0027)")
        return data

    @model_validator(mode="after")
    def _check(self) -> JudgeRouteConfig:
        unknown = sorted(set(self.candidates) - NOW_REASONS)
        if unknown:
            raise ValueError(
                f"understanding.judge.candidates: {unknown} are not pre-filter reasons for "
                f"judging a clip first; use some of {sorted(NOW_REASONS)}"
            )
        return self

    @property
    def two_judges(self) -> bool:
        """Whether a cloud judge works next to the local one (`cloud` or `compare`)."""
        return self.mode != "local"


MAX_VEHICLES = 6  # household vehicles in all; every one listed costs tokens on every call


class HouseholdVehicle(StrictModel):
    """One of the household's own vehicles (docs/configuration.md#household-vehicles,
    ADR-0032). Both judges are told its description on the cameras in `cameras`; its
    plate and reference photo go to a cloud judge only with `share_identities`."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=32)  # never told to a model
    description: str = Field(min_length=3, max_length=120)  # what the judge is told
    title: str | None = Field(default=None, max_length=40)  # in alerts; default: description
    plate: str | None = Field(default=None, max_length=16)
    reference: Path | None = None  # a photo of it, cut from one of the cameras' frames
    cameras: list[str] | Literal["all"] = "all"  # where it usually stands

    @model_validator(mode="after")
    def _check(self) -> HouseholdVehicle:
        self.description = " ".join(self.description.split())
        if self.plate is not None:
            self.plate = " ".join(self.plate.split()) or None
        if self.reference is not None:
            self.reference = self.reference.expanduser()
        if self.cameras != "all":
            _check_camera_names(self.cameras, f"understanding.household.vehicles '{self.id}'")
        return self

    @property
    def name(self) -> str:
        """What a person reads in an alert."""
        return self.title or self.description

    def parks_at(self, camera: str) -> bool:
        return self.cameras == "all" or camera in self.cameras


class HouseholdConfig(StrictModel):
    """What the household owns that the judges should know (ADR-0032): its vehicles."""

    vehicles: list[HouseholdVehicle] = Field(default_factory=list, max_length=MAX_VEHICLES)

    @model_validator(mode="after")
    def _check(self) -> HouseholdConfig:
        ids = [vehicle.id for vehicle in self.vehicles]
        twice = sorted({i for i in ids if ids.count(i) > 1})
        if twice:
            raise ValueError(f"understanding.household.vehicles: id {twice} is used twice")
        return self

    def vehicles_at(self, camera: str) -> list[HouseholdVehicle]:
        """The vehicles that usually stand in view of `camera`, in the config's order."""
        return [vehicle for vehicle in self.vehicles if vehicle.parks_at(camera)]


class PreferencesConfig(StrictModel):
    """What the household finds useful, learned from its ratings
    (docs/configuration.md#preferences, ADR-0033).

    `enabled`: both judges hear a short list of examples per camera, the judge's own
    one-line descriptions of alerts the household rated useful or not needed, apart from
    the policy, and answer whether this event looks like one the household wants. With
    `lower`, an alert they say the household does not want goes to the evening digest
    instead of waking anyone; it is never dropped, and never when it is protected: a
    scenario of a `wake: always` level, one named in `protect` or `calibration.protect`,
    someone not recognised in the `night` window, a level the recurrence rule raised.
    Nothing is ever raised. With `suggest`, a clear pattern (`suggest_after` ratings, none
    useful) becomes a proposed policy rule in Telegram, applied only when the household
    taps Apply."""

    enabled: bool = False
    lower: bool = True  # false: the judges' answer is kept on the event, nothing moves
    examples: int = Field(default=3, ge=1, le=8)  # per kind (useful, not needed), per camera
    recency: str = "30d"  # older ratings are not examples
    example_chars: int = Field(default=90, ge=40, le=200)  # one description, at most
    # every example line a judge hears, at most this many characters in all: a local
    # model's slot is small (2048 tokens on a shared llama.cpp server), a cloud's is not
    local_chars: int = Field(default=240, ge=0, le=2000)
    cloud_chars: int = Field(default=900, ge=0, le=4000)
    night: str = "21:00-07:00"  # local time: someone not recognised then is never lowered
    protect: list[str] = Field(default_factory=list)  # scenarios or levels never lowered
    suggest: bool = True
    suggest_after: int = Field(default=8, ge=3, le=100)  # rated, none of them useful
    suggest_window: str = "30d"

    @model_validator(mode="after")
    def _check(self) -> PreferencesConfig:
        _duration(self.recency, "understanding.preferences.recency")
        _duration(self.suggest_window, "understanding.preferences.suggest_window")
        window_minutes(self.night, "understanding.preferences.night")
        return self

    @property
    def recency_s(self) -> float:
        return _duration(self.recency, "recency")

    @property
    def suggest_window_s(self) -> float:
        return _duration(self.suggest_window, "suggest_window")

    @property
    def night_minutes(self) -> tuple[int, int]:
        return window_minutes(self.night, "night")


class UnderstandingConfig(StrictModel):
    vlm: VlmConfig = VlmConfig()
    judge: JudgeRouteConfig = Field(default_factory=JudgeRouteConfig)
    deep: DeepConfig = Field(default_factory=DeepConfig)
    triage: TriageConfig = Field(default_factory=TriageConfig)
    windows: WindowsConfig = Field(default_factory=WindowsConfig)
    camera_ai: CameraAiConfig = Field(default_factory=CameraAiConfig)
    household: HouseholdConfig = Field(default_factory=HouseholdConfig)
    preferences: PreferencesConfig = Field(default_factory=PreferencesConfig)

    @model_validator(mode="after")
    def _deep_backend(self) -> UnderstandingConfig:
        if self.deep.enabled and self.deep.backend == "cloud" and self.vlm.cloud is None:
            raise ValueError(
                "understanding.deep.backend is cloud but understanding.vlm has no cloud: section"
            )
        if self.judge.two_judges and self.vlm.cloud is None:
            raise ValueError(
                f"understanding.judge.mode is {self.judge.mode} but understanding.vlm has no "
                "cloud: section; add one (docs/cloud-judge.md)"
            )
        if self.judge.second_look is not None and self.vlm.cloud is None:
            raise ValueError(
                "understanding.judge.second_look needs a cloud: section in understanding.vlm "
                "(its key and limits; docs/cloud-judge.md)"
            )
        return self


class Sensitivity(StrEnum):
    relaxed = "relaxed"
    balanced = "balanced"
    paranoid = "paranoid"

    @property
    def min_confidence(self) -> float:
        """How sure the judge must be before an alert counts (below it: silent)."""
        return {"relaxed": 0.75, "balanced": 0.5, "paranoid": 0.0}[self.value]


class Wake(StrEnum):
    """Who gets woken for a verdict at a level (docs/telegram.md#levels)."""

    always = "always"  # immediately, also in quiet hours and when only known people are seen
    unless_quiet = "unless_quiet"  # immediately, except in quiet hours (then the digest)
    unless_known = "unless_known"  # immediately, unless only known people are seen or quiet
    never = "never"  # not an alert: the digest only (vocabulary for what is ordinary)


OTHER_SCENARIO = "other"  # the judge's catch-all: none of a policy's scenarios (never alerts)
_RESERVED_SCENARIOS = frozenset({OTHER_SCENARIO, "unsure", "unclear", "unlabelled"})
_SCENARIO_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class ScenarioConfig(StrictModel):
    description: str = Field(min_length=1)  # what the judge is told this scenario means
    title: str | None = Field(default=None, max_length=40)  # short name in digests


class LevelConfig(StrictModel):
    """One severity level of a policy: the scenarios that belong to it and who wakes."""

    title: str | None = Field(default=None, max_length=40)  # e.g. "critical", shown in alerts
    wake: Wake = Wake.unless_quiet
    scenarios: dict[str, str | ScenarioConfig] = Field(min_length=1)

    def scenario_configs(self) -> dict[str, ScenarioConfig]:
        return {
            key: value if isinstance(value, ScenarioConfig) else ScenarioConfig(description=value)
            for key, value in self.scenarios.items()
        }


class RecurrenceConfig(StrictModel):
    """The same unknown face coming back raises a verdict to `raise_to` (ADR-0014).

    Needs `people.track_unknown`. Only a verdict that named a scenario of a level below
    `raise_to` is raised; `other`, an abstention and a verdict already at or above it
    stay as the judge said. Behaviour over time only: how often and where."""

    raise_to: str  # a level of this policy
    sightings: int = Field(default=3, ge=2, le=100)  # the same face this many times...
    within: str = "24h"  # ...within this window, this sighting included
    cameras: int | None = Field(default=2, ge=2, le=20)  # or on this many cameras...
    cameras_within: str = "10m"  # ...within this window; `cameras: null` turns it off
    suspicious: bool = True  # an identity marked suspicious raises on every sighting

    @model_validator(mode="after")
    def _check(self) -> RecurrenceConfig:
        _duration(self.within, "recurrence.within")
        _duration(self.cameras_within, "recurrence.cameras_within")
        return self

    @property
    def within_s(self) -> float:
        return _duration(self.within, "within")

    @property
    def cameras_within_s(self) -> float:
        return _duration(self.cameras_within, "cameras_within")


class VehicleRuleConfig(StrictModel):
    """Someone at one of the household's vehicles (`understanding.household.vehicles`,
    ADR-0032): when the judge says a person touched, opened, leaned into, looked inside,
    sat on or hit one, the verdict's scenario follows who it was.

    `stranger`: anyone the local face check did not recognise as someone enrolled (an
    unreadable face, a familiar neighbour and a judge that saw more people than were
    recognised included): a verdict below this scenario's level is raised to it.
    `household`: everyone the judge counted was recognised as enrolled: a verdict that
    named `stranger` is lowered to this one. Both are scenarios of this policy.

    `trust` (ADR-0038): scenarios whose own words say nobody touched a car (walked past,
    drove past). When the judge named one of them, its reading stands within
    `trust_hours` (local time; none: at any hour) and the rule raises nothing; outside
    those hours anyone not recognised that close to a household vehicle is still the
    `stranger` scenario. A judge that counted nobody (`persons: 0`) is never read as a
    stranger, whatever `trust` says: a cat on the bonnet or the car driving off is not
    someone at it."""

    stranger: str
    household: str | None = None
    trust: list[str] = Field(default_factory=list)
    trust_hours: str | None = None

    @model_validator(mode="after")
    def _check(self) -> VehicleRuleConfig:
        if self.trust_hours is not None:
            window_minutes(self.trust_hours, "household_vehicles.trust_hours")
        if self.stranger in self.trust:
            raise ValueError(
                f"household_vehicles.trust cannot name the stranger scenario '{self.stranger}'"
            )
        return self

    @property
    def trust_window(self) -> tuple[int, int] | None:
        if self.trust_hours is None:
            return None
        return window_minutes(self.trust_hours, "household_vehicles.trust_hours")


class DigestRuleConfig(StrictModel):
    """A verdict naming `scenario` on one of `cameras`, within `hours` (local time, may
    wrap midnight; none: all day), goes to the evening digest instead of waking anyone
    (ADR-0033). Written by hand, or by Vidette when the household taps Apply under a
    suggestion. The protections of `understanding.preferences` hold for it too: someone
    not recognised at night and a level raised by recurrence still wake. A scenario of a
    `wake: always` level cannot be named."""

    scenario: str
    cameras: list[str] | Literal["all"] = "all"
    hours: str | None = None
    note: str | None = Field(default=None, max_length=200)  # why: the evidence, when added

    @model_validator(mode="after")
    def _check(self) -> DigestRuleConfig:
        if self.hours is not None:
            window_minutes(self.hours, f"digest_only {self.scenario}: hours")
        return self

    def covers(self, scenario: str | None, camera: str, minute_of_day: int) -> bool:
        if scenario != self.scenario:
            return False
        if self.cameras != "all" and camera not in self.cameras:
            return False
        if self.hours is None:
            return True
        return in_window(window_minutes(self.hours, "hours"), minute_of_day)


class PolicyConfig(StrictModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str
    cameras: list[str] | Literal["all"] = "all"  # Frigate camera names
    sensitivity: Sensitivity = Sensitivity.balanced
    actions: list[str] = Field(default_factory=lambda: ["notify"])
    # With people: enabled, "quiet": the household's own comings and goings need no alert.
    # An alert, at any level, goes to the digest when the face check is sure everyone
    # present is enrolled (ADR-0037); a judge without levels is also told so. "judge" only
    # reports who was seen (docs/people.md).
    known_people: Literal["judge", "quiet"] = "judge"
    # Levels (docs/telegram.md#levels): the judge picks one scenario, the scenario's level
    # decides whether it is an alert and who wakes. Highest level first. Without levels the
    # judge answers alert / silent, and an alert wakes like `unless_quiet`.
    levels: dict[str, LevelConfig] = Field(default_factory=dict)
    # Repeated presence of the same unknown face raises the level (docs/people.md, ADR-0014)
    recurrence: RecurrenceConfig | None = None
    # Someone at one of the household's vehicles: which scenario it is (ADR-0032)
    household_vehicles: VehicleRuleConfig | None = None
    # Scenarios that go to the digest on some cameras and hours (ADR-0033)
    digest_only: list[DigestRuleConfig] = Field(default_factory=list)
    # Scenarios whose alert from the first seconds of a recording (an early window) waits
    # for the whole clip, at most as long as an alert waits for its clip (ADR-0045)
    early_waits: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_early_waits(self) -> PolicyConfig:
        scenarios = [s for level in self.levels.values() for s in level.scenarios]
        for scenario in self.early_waits:
            if scenario not in scenarios:
                found = ", ".join(scenarios) or "none: add levels first"
                raise ValueError(
                    f"policy '{self.name}': early_waits '{scenario}' is not a scenario of "
                    f"this policy ({found})"
                )
        return self

    @model_validator(mode="after")
    def _check_digest_only(self) -> PolicyConfig:
        for rule in self.digest_only:
            found = self.scenario_level(rule.scenario)
            if found is None:
                scenarios = [s for level in self.levels.values() for s in level.scenarios]
                raise ValueError(
                    f"policy '{self.name}': digest_only scenario '{rule.scenario}' is not a "
                    f"scenario of this policy ({', '.join(scenarios) or 'none: add levels'})"
                )
            if found[1].wake is Wake.always:
                raise ValueError(
                    f"policy '{self.name}': digest_only cannot name '{rule.scenario}': its "
                    f"level '{found[0]}' wakes always; move the scenario to another level "
                    "if it should not"
                )
        return self

    @model_validator(mode="after")
    def _check_recurrence(self) -> PolicyConfig:
        if self.recurrence is not None and self.recurrence.raise_to not in self.levels:
            names = ", ".join(self.levels) or "none: add levels first"
            raise ValueError(
                f"policy '{self.name}': recurrence.raise_to '{self.recurrence.raise_to}' is not "
                f"a level of this policy ({names})"
            )
        return self

    @model_validator(mode="after")
    def _check_vehicle_rule(self) -> PolicyConfig:
        rule = self.household_vehicles
        if rule is None:
            return self
        scenarios = [s for level in self.levels.values() for s in level.scenarios]
        named = [("stranger", rule.stranger), ("household", rule.household)]
        named += [("trust", scenario) for scenario in rule.trust]
        for key, scenario in named:
            if scenario is not None and scenario not in scenarios:
                found = ", ".join(scenarios) or "none: add levels first"
                raise ValueError(
                    f"policy '{self.name}': household_vehicles.{key} '{scenario}' is not a "
                    f"scenario of this policy ({found})"
                )
        return self

    @model_validator(mode="after")
    def _check_levels(self) -> PolicyConfig:
        seen: set[str] = set()
        for level_name, level in self.levels.items():
            if not _SCENARIO_RE.match(level_name):
                raise ValueError(
                    f"policy '{self.name}': level '{level_name}' must be lower case letters, "
                    "digits and '_'"
                )
            for scenario in level.scenarios:
                if not _SCENARIO_RE.match(scenario):
                    raise ValueError(
                        f"policy '{self.name}': scenario '{scenario}' must be lower case "
                        "letters, digits and '_' (snake_case)"
                    )
                if scenario in _RESERVED_SCENARIOS:
                    raise ValueError(
                        f"policy '{self.name}': scenario '{scenario}' is reserved; "
                        f"'{OTHER_SCENARIO}' (none of the scenarios) is always there"
                    )
                if scenario in seen:
                    raise ValueError(
                        f"policy '{self.name}': scenario '{scenario}' is in two levels"
                    )
                seen.add(scenario)
        return self

    def scenario_level(self, scenario: str | None) -> tuple[str, LevelConfig] | None:
        """The level a scenario belongs to; None for `other`, unknown names, no levels."""
        for name, level in self.levels.items():
            if scenario in level.scenarios:
                return name, level
        return None

    def scenario_configs(self) -> dict[str, ScenarioConfig]:
        """Every scenario of every level, in level order."""
        merged: dict[str, ScenarioConfig] = {}
        for level in self.levels.values():
            merged.update(level.scenario_configs())
        return merged

    def wake_for(self, scenario: str | None) -> Wake:
        """How a verdict naming `scenario` wakes people (an alert, for a policy without
        levels, wakes `unless_quiet`)."""
        if not self.levels:
            return Wake.unless_quiet
        found = self.scenario_level(scenario)
        return Wake.never if found is None else found[1].wake


class CalibrationConfig(StrictModel):
    """👍/👎 change who is woken for a scenario on a camera (docs/calibration.md, ADR-0020).

    One step at a time, only after `marks` false alarms and no 👍 since the last change:
    first a confidence bar (`bar`), then the digest only. Scenarios of a `wake: always`
    level, and those named in `protect`, get at most a bar of `protected_bar` and never
    leave the alerts. The policy file is never written; every change is stored, shown and
    can be taken back."""

    enabled: bool = True
    marks: int = Field(default=4, ge=2, le=100)  # 👎 for one step, with no 👍 among them
    window: str = "14d"  # marks older than this do not count
    bar: float = Field(default=0.9, gt=0.0, le=1.0)  # the first step: wakes from this sure
    protected_bar: float = Field(default=0.75, gt=0.0, le=1.0)  # the most for protected
    protect: list[str] = Field(default_factory=list)  # more scenarios or levels kept loud

    @model_validator(mode="after")
    def _check(self) -> CalibrationConfig:
        _duration(self.window, "calibration.window")
        if self.protected_bar > self.bar:
            raise ValueError("calibration.protected_bar must not be above calibration.bar")
        return self

    @property
    def window_s(self) -> float:
        return _duration(self.window, "window")


def _default_people_dir() -> Path:
    base = os.environ.get("VIDETTE_DATA")
    return (Path(base) if base else Path("~/vidette-data")).expanduser() / "people"


def _default_identities_dir() -> Path:
    base = os.environ.get("VIDETTE_DATA")
    return (Path(base) if base else Path("~/vidette-data")).expanduser() / "identities"


class IdentityMergeConfig(StrictModel):
    """The merge pass (ADR-0018): identities that are certainly one person, joined after
    the fact, every merge audited and reversible (`vidette people merge`)."""

    auto: bool = True  # vidette serve runs it after new sightings, at most every `every`
    every: str = "30m"
    clear: float = Field(default=0.5, ge=0.3, le=0.95)  # best clear-face cosine
    clear_floor: float = Field(default=0.4, ge=0.0, le=0.95)  # every clear pair at least
    margin: float = Field(default=0.06, ge=0.0, le=0.3)  # over the next candidate, both ways
    same_moment: float = Field(default=0.85, ge=0.5, le=1.0)  # any faces, one camera...
    same_moment_within: str = "10m"  # ...this close in time

    @model_validator(mode="after")
    def _check(self) -> IdentityMergeConfig:
        if _duration(self.every, "people.identities.merge.every") < 60:
            raise ValueError("people.identities.merge.every must be at least 1m")
        _duration(self.same_moment_within, "people.identities.merge.same_moment_within")
        if self.clear_floor > self.clear:
            raise ValueError("people.identities.merge.clear_floor cannot exceed clear")
        return self

    @property
    def every_s(self) -> float:
        return _duration(self.every, "every")

    @property
    def same_moment_within_s(self) -> float:
        return _duration(self.same_moment_within, "same_moment_within")


class IdentitiesConfig(StrictModel):
    """Anonymous identities for faces nobody enrolled (`people.track_unknown`, ADR-0014,
    ADR-0016): every person whose face the check found gets one.

    The folder holds face embeddings and crops of people who never agreed to anything:
    outside any git repository, owner-only, and pruned after `retention_days`."""

    dir: Path = Field(default_factory=_default_identities_dir)
    merge: IdentityMergeConfig = Field(default_factory=IdentityMergeConfig)
    match: float = Field(default=0.5, ge=0.3, le=0.95)  # SFace cosine to join an identity
    margin: float = Field(default=0.06, ge=0.0, le=0.3)  # over the next-closest identity
    # readable faces smaller than this are not compared with identities at all...
    min_face_px: int = Field(default=40, ge=16, le=400)
    # ...and a face must be this tall to start one: smaller ones join an identity they
    # clearly match or stay an unnumbered stranger of their clip (ADR-0034). Measured in
    # the frames the face check looks at (at most 1920 px on their long side)
    start_min_face_px: int = Field(default=64, ge=16, le=400)
    near_known: float = Field(default=0.3, ge=0.0, le=0.95)  # probably them: never raises
    retention_days: int = Field(default=30, ge=1, le=3650)  # unnamed, unflagged ones

    @model_validator(mode="after")
    def _expand(self) -> IdentitiesConfig:
        self.dir = self.dir.expanduser()
        return self


class PeopleConfig(StrictModel):
    """Known people (docs/people.md, ADR-0012): local face recognition, opt-in.

    Needs `pip install 'vidette[people]'` and the two model files (`vidette people
    models`). The folder holds biometric data: it must be outside any git repository and
    is kept readable by its owner only."""

    enabled: bool = False
    dir: Path = Field(default_factory=_default_people_dir)
    models_dir: Path | None = None  # default ~/.cache/vidette/models
    threshold: float = Field(default=0.4, ge=0.2, le=0.95)  # SFace cosine similarity
    min_face_px: int = Field(default=40, ge=16, le=400)  # smaller faces are "unclear"
    frames_per_second: float = Field(default=2.0, gt=0, le=10)  # sampled from each clip
    max_frames: int = Field(default=24, ge=1, le=120)
    max_faces_per_person: int = Field(default=60, ge=5, le=500)
    # A second look around every face found, for its sharpest moment (ADR-0016): this many
    # frames a second, at most `extra_frames` more frames a clip (0 turns it off).
    extra_fps: float = Field(default=6.0, gt=0, le=30)
    extra_frames: int = Field(default=24, ge=0, le=240)
    # Anonymous identities for faces nobody enrolled (docs/people.md, ADR-0014): off by
    # default; biometric data of passers-by, local only, pruned after retention_days.
    track_unknown: bool = False
    identities: IdentitiesConfig = Field(default_factory=IdentitiesConfig)

    @model_validator(mode="after")
    def _expand(self) -> PeopleConfig:
        self.dir = self.dir.expanduser()
        if self.models_dir is not None:
            self.models_dir = self.models_dir.expanduser()
        return self


class ChannelKind(StrEnum):
    webpush = "webpush"
    apprise = "apprise"
    webhook = "webhook"


class ChannelConfig(StrictModel):
    kind: ChannelKind
    enabled: bool = True
    url: str | None = None
    secret: str | None = None
    include: list[str] = Field(default_factory=lambda: ["summary", "snapshot_url", "clip_url"])

    @model_validator(mode="after")
    def _required_fields(self) -> ChannelConfig:
        if self.kind in (ChannelKind.webhook, ChannelKind.apprise) and not self.url:
            raise ValueError(f"channel kind '{self.kind.value}' requires 'url'")
        if self.kind is ChannelKind.webhook and not self.secret:
            raise ValueError(
                "webhook channels require 'secret' (use ${ENV_VAR}) — unsigned webhooks are "
                "spoofable; see docs/events-and-automations.md"
            )
        return self


class NotifyRule(StrictModel):
    # Named `when` (not `on`): YAML 1.1 parses a bare `on` key as boolean True — a footgun
    # we refuse to ship to users.
    when: str = "event.confirmed"  # exact type, or a pattern like 'event.*' / 'system.*'
    channels: list[str] = Field(min_length=1)


class TelegramTopic(StrictModel):
    """Forum topics (message_thread_id) of one chat: where alerts and digests go."""

    alerts: int | None = None
    digest: int | None = None


def _parse_topics(value: object) -> object:
    """`<chat>:alerts=<thread>,digest=<thread>;<chat>:…` → {chat: {alerts, digest}}."""
    if not isinstance(value, str):
        return value
    topics: dict[str, dict[str, str]] = {}
    for number, part in enumerate((p.strip() for p in value.split(";")), start=1):
        if not part:
            continue
        chat, sep, rest = part.partition(":")
        pairs = [pair.partition("=") for pair in rest.split(",") if pair.strip()]
        if not sep or not chat.strip() or not pairs or any(not eq for _k, eq, _v in pairs):
            raise ValueError(
                f"notifications.telegram.topics: entry {number} is not "
                "'<chat>:alerts=<thread>,digest=<thread>'"
            )
        topics[chat.strip()] = {k.strip(): v.strip() for k, _eq, v in pairs}
    return topics


REVIEW_EARLIEST = 9 * 60  # no review offer before 09:00 local time...
REVIEW_LATEST = 22 * 60  # ...and none started after 22:00 (it runs for at most two hours)


class LabelReviewConfig(StrictModel):
    """Labelling clips one by one in the bot (/label; docs/label.md, In Telegram): a short
    video, the model's guess, a few buttons; the answer is a reviewed label."""

    enabled: bool = True
    batch: int = Field(default=10, ge=1, le=50)  # clips per session ("3 of 10")
    clip_max: str = "15s"  # the video around the moment; at most 15 s, small H.264
    # Once a day at `offer_at` (local time, 09:00 to 22:00) the bot offers this many clips
    # when drafts are waiting; 0: only when asked with /label.
    offer: int = Field(default=0, ge=0, le=20)
    offer_at: str = "19:00"
    chats: Literal["first", "all"] = "first"  # who reviews: the first allowed chat or all
    # What is offered, by the camera that recorded it (labels.yaml `devices:`): picture
    # quality (weak, good, unknown; empty: any), vendor or model names (empty: any), and
    # whether clips of replaced cameras are offered too.
    quality: list[Literal["weak", "good", "unknown"]] = Field(default_factory=list)
    devices: list[str] = Field(default_factory=list)
    replaced: bool = False

    @model_validator(mode="after")
    def _check(self) -> LabelReviewConfig:
        longest = _duration(self.clip_max, "notifications.telegram.review.clip_max")
        if not 5 <= longest <= 15:
            raise ValueError("notifications.telegram.review.clip_max must be 5s to 15s")
        at = _local_minutes(self.offer_at)
        if at is None or not REVIEW_EARLIEST <= at <= REVIEW_LATEST:
            raise ValueError(
                "notifications.telegram.review.offer_at must be a local time from 09:00 to "
                "22:00 (no offers at night)"
            )
        return self

    @property
    def clip_max_s(self) -> float:
        return _duration(self.clip_max, "clip_max")

    @property
    def offer_minutes(self) -> int:
        at = _local_minutes(self.offer_at)
        assert at is not None  # _check
        return at


class TelegramConfig(StrictModel):
    """The Telegram bot (docs/telegram.md, ADR-0013): alerts with feedback buttons,
    hourly digests, /status /live /quiet. Long polling only: no webhook, no open port."""

    enabled: bool = True
    token: SecretStr  # ${VIDETTE_TELEGRAM_BOT_TOKEN}; never a literal, never logged
    # Chats that may talk to the bot; everything else is ignored. "id1,id2" or a list.
    allowed_chats: list[int] = Field(min_length=1)
    topics: dict[int, TelegramTopic] = Field(default_factory=dict)
    # Who gets alerts and digests: "first" (only the first allowed chat: a trial run) or
    # "all". Commands are answered in every allowed chat either way.
    recipients: Literal["first", "all"] = "all"
    # The bot's language: every message, button and digest (vidette.telegram.i18n), and the
    # language the judge, deep analysis and the assistant write in unless
    # understanding.vlm.language says otherwise.
    language: Literal["en", "ru"] = "en"
    # Names of recognized people in messages and on the "This is ..." buttons. Off: "known".
    names: bool = False
    frames: int = Field(default=3, ge=1, le=9)  # album frames that show the subject
    max_video_mb: float = Field(default=20, gt=0, le=50)  # bigger clips are linked
    # The clip under an alert is the part about it (vidette.telegram.excerpt): from
    # `clip_pad` before the person or subject is first seen to `clip_pad` after the last
    # time, at most `clip_max`; the whole recording comes with the alert's 🎞 button.
    # clip_max "0s": always the whole recording.
    clip_pad: str = "4s"
    clip_max: str = "25s"
    collapse: str = "5m"  # one camera's alerts within this window become one message
    # The day's digest, once, silently, at this local time ("HH:MM"), and only when it has
    # something that needs a look; null: only on request (/status, or asking the bot).
    digest_at: str | None = "21:00"
    # A digest that could not go at `digest_at` (the service was down, Telegram could not
    # be reached) is still sent until this local time the same evening, then not at all;
    # null, or a time not after `digest_at`: until midnight.
    digest_until: str | None = "23:30"
    # Removed (the hourly digest was noise): accepted and ignored, `vidette validate` says so.
    digest_every: str | None = None
    digest_settle: str | None = None
    quiet_for: str = "1h"  # /quiet
    # An alert Telegram could not take (no connection, 429, 5xx) waits and is sent when it
    # answers again, marked as late, for this long after it was due; "0": dropped at once,
    # as before (the digest lists it).
    late_alerts_for: str = "2h"
    labels: bool = True  # answers become reviewed labels in the clip's dataset
    review: LabelReviewConfig = Field(default_factory=LabelReviewConfig)  # /label
    camera_names: dict[str, str] = Field(default_factory=dict)  # camera → name in messages
    # base URL a phone can open for clips too big to send (default server.base_url); a
    # local or home-network address is never linked: such clips go as files up to 49 MB
    clip_url: str | None = None
    api_url: str = "https://api.telegram.org"

    @model_validator(mode="before")
    @classmethod
    def _removed_keys(cls, data: object) -> object:
        if isinstance(data, dict) and "live" in data:
            raise ValueError(
                "notifications.telegram.live was removed: live view will be part of the "
                "Vidette app itself, not links to a separate restreamer; delete the "
                "section (docs/telegram.md)"
            )
        return data

    @field_validator("allowed_chats", mode="before")
    @classmethod
    def _chats_from_text(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
        return value

    @field_validator("topics", mode="before")
    @classmethod
    def _topics_from_text(cls, value: object) -> object:
        return _parse_topics(value)

    @model_validator(mode="after")
    def _check(self) -> TelegramConfig:
        token = self.token.get_secret_value()
        if not re.match(r"^\d+:[A-Za-z0-9_-]{20,}$", token):
            raise ValueError(
                "notifications.telegram.token does not look like a bot token "
                "(<digits>:<letters>); reference it as ${VIDETTE_TELEGRAM_BOT_TOKEN}"
            )
        if len(set(self.allowed_chats)) != len(self.allowed_chats):
            raise ValueError("notifications.telegram.allowed_chats lists a chat twice")
        for chat in self.topics:
            if chat not in self.allowed_chats:
                raise ValueError(
                    "notifications.telegram.topics names a chat that is not in allowed_chats"
                )
        for key in ("collapse", "quiet_for", "late_alerts_for", "clip_pad", "clip_max"):
            _duration(getattr(self, key), f"notifications.telegram.{key}")
        longest = _duration(self.clip_max, "notifications.telegram.clip_max")
        if 0 < longest < 5:
            raise ValueError(
                "notifications.telegram.clip_max must be at least 5s, or 0s for the whole clip"
            )
        if self.digest_at is not None and self.digest_minutes is None:
            raise ValueError(
                "notifications.telegram.digest_at must be a local time like 21:00, or null "
                "for a digest only on request"
            )
        if self.digest_until is not None:
            until = _local_minutes(self.digest_until)
            if until is None:
                raise ValueError(
                    "notifications.telegram.digest_until must be a local time like 23:30, or "
                    "null for until midnight"
                )
            at = self.digest_minutes
            if "digest_until" in self.model_fields_set and at is not None and until <= at:
                raise ValueError(
                    "notifications.telegram.digest_until must be later than digest_at, the "
                    "same evening (or null for until midnight)"
                )
        _check_http_url(self.api_url, "notifications.telegram.api_url")
        self.api_url = self.api_url.rstrip("/")
        if self.clip_url is not None:
            _check_http_url(self.clip_url, "notifications.telegram.clip_url")
            self.clip_url = self.clip_url.rstrip("/")
        return self

    def seconds(
        self, key: Literal["collapse", "quiet_for", "late_alerts_for", "clip_pad", "clip_max"]
    ) -> float:
        return _duration(getattr(self, key), key)

    @property
    def digest_minutes(self) -> int | None:
        """`digest_at` as minutes after local midnight; None when off or malformed."""
        return _local_minutes(self.digest_at)

    @property
    def digest_until_minutes(self) -> int:
        """Until when (minutes after local midnight) a late digest still goes: `digest_until`,
        or midnight (1440) when it is null or not after `digest_at`."""
        until = _local_minutes(self.digest_until)
        return until if until is not None and until > (self.digest_minutes or 0) else 24 * 60

    @property
    def recipient_chats(self) -> list[int]:
        return self.allowed_chats[:1] if self.recipients == "first" else list(self.allowed_chats)


class NotificationsConfig(StrictModel):
    channels: dict[str, ChannelConfig] = Field(default_factory=dict)
    rules: list[NotifyRule] = Field(default_factory=list)
    telegram: TelegramConfig | None = None


class MqttConfig(StrictModel):
    """Vidette's own outbound MQTT (verdict events, HA discovery). May be the same broker
    Frigate uses; it is configured separately on purpose."""

    enabled: bool = False
    host: str | None = None
    port: int = Field(default=1883, ge=1, le=65535)
    username: str | None = None
    password: str | None = None
    topic_prefix: str = "vidette"
    discovery: bool = True  # Home Assistant MQTT discovery

    @model_validator(mode="after")
    def _host_if_enabled(self) -> MqttConfig:
        if self.enabled and not self.host:
            raise ValueError("integrations.mqtt.enabled requires 'host'")
        return self


class IntegrationsConfig(StrictModel):
    mqtt: MqttConfig = MqttConfig()


class TelemetryConfig(StrictModel):
    # Nothing is sent today either way; the key exists so the promise stays visible.
    enabled: bool = False


class CrossCameraConfig(StrictModel):
    """The other cameras at the moment of an event (ADR-0017): which clips count as "at
    the same moment", and which cameras' clips can arrive late."""

    before: str = "15s"  # look this long before the moment (when a person was first seen)
    after: str = "45s"  # ...and this long after it
    # Cameras whose video reaches the collector late (a battery camera behind a base
    # station: measured 0 to 100 s, different every wake). Their clips are searched that
    # much later and shown as approximate in time. camera id → duration.
    lag_up_to: dict[str, str] = Field(default_factory=dict)
    max_video_mb: float = Field(default=19, gt=0, le=50)  # a longer mosaic is split

    @model_validator(mode="after")
    def _check(self) -> CrossCameraConfig:
        _duration(self.before, "cross_camera.before")
        _duration(self.after, "cross_camera.after")
        for camera, lag in self.lag_up_to.items():
            _duration(lag, f"cross_camera.lag_up_to.{camera}")
        return self

    def seconds(self, key: Literal["before", "after"]) -> float:
        return _duration(getattr(self, key), key)

    def lag_s(self, camera: str) -> float:
        lag = self.lag_up_to.get(camera)
        return 0.0 if lag is None else _duration(lag, camera)


class AlarmConfig(StrictModel):
    """The alarm (ADR-0047, docs/telegram.md#the-alarm): the siren and the spotlight of
    these cameras switched on together from the bot, and left on until someone switches
    them off. Each camera must be listed under `understanding.camera_ai.cameras` (its
    address and credentials file); a camera without a siren or a spotlight (its
    `GetAbility`) is left out. Empty: no alarm buttons."""

    cameras: list[str] = Field(default_factory=list)
    remind_every: str = "5m"  # while on, both recipients are reminded this often
    keep_on_every: str = "1m"  # while on, the cameras are told again this often

    @model_validator(mode="after")
    def _check(self) -> AlarmConfig:
        _check_camera_names(self.cameras, "alarm.cameras")
        if _duration(self.remind_every, "alarm.remind_every") < 60:
            raise ValueError("alarm.remind_every must be at least 1m")
        if _duration(self.keep_on_every, "alarm.keep_on_every") < 10:
            raise ValueError("alarm.keep_on_every must be at least 10s")
        return self

    @property
    def remind_every_s(self) -> float:
        return _duration(self.remind_every, "remind_every")

    @property
    def keep_on_every_s(self) -> float:
        return _duration(self.keep_on_every, "keep_on_every")


class IncidentConfig(StrictModel):
    """What happened across cameras (ADR-0022, docs/incidents.md).

    When an alert goes out: events on the other cameras within `link_within` that had a
    person are linked to it (the same face; else, on neighbouring cameras, similar
    clothes and timing; else only "at the same time"), the alert says so in one line,
    and every camera keeps everything it sees for `keep_for` (incident mode: the
    collectors read a file next to the database)."""

    enabled: bool = True
    keep_for: str = "10m"  # incident mode after an alert; "0s": off
    # and from this long before the alert's clip, out of the cameras' rings (ADR-0048):
    # a stay has no hole where nothing moved the motion gate before the alert
    keep_before: str = "1m"
    link_within: str = "3m"  # other cameras' events this close to the alert are looked at
    # Cameras a person can walk between in that time, camera → its neighbours (either
    # direction counts). Empty: every camera is every other's neighbour (one house).
    neighbours: dict[str, list[str]] = Field(default_factory=dict)
    # Clothing colours (torso and legs, never the head) as a cue when no face matches,
    # only to say "probably the same person" next to an alert (ADR-0022). Off by default:
    # it is an appearance attribute, which Vidette otherwise never uses (ADR-0014).
    look: bool = False
    look_threshold: float = Field(default=0.88, ge=0.5, le=1.0)  # coloured clothes
    look_threshold_grey: float = Field(default=0.95, ge=0.5, le=1.0)  # night infrared
    # Clothes are compared only between two events that surely had a person (ADR-0023):
    # the pre-filter's detector score at least `look_min_person`, or the judge counted a
    # person and a detector box reached it. The clothes come only from boxes that sure
    # and at least `look_min_box_px` tall on the frame they are read from (at most
    # 1280 px on its long side).
    look_min_person: float = Field(default=0.65, ge=0.3, le=0.95)
    look_min_box_px: int = Field(default=96, ge=32, le=720)
    # "Probably the same person" also needs the judge's model to answer "yes" on the two
    # best crops side by side; no answer within this long (or no model) leaves only "at
    # the same time". The alert never waits for it: its text is edited when links are in.
    look_confirm_timeout: str = "90s"
    mode_file: Path | None = None  # default: incident-mode.json next to the database

    @model_validator(mode="after")
    def _check(self) -> IncidentConfig:
        _duration(self.keep_for, "incident.keep_for")
        if _duration(self.keep_before, "incident.keep_before") > 600:
            raise ValueError("incident.keep_before is at most 10m (a ring holds minutes)")
        _duration(self.link_within, "incident.link_within")
        if _duration(self.look_confirm_timeout, "incident.look_confirm_timeout") <= 0:
            raise ValueError("incident.look_confirm_timeout must be more than 0")
        for camera, others in self.neighbours.items():
            _check_camera_names([camera, *others], "incident.neighbours")
        if self.mode_file is not None:
            self.mode_file = self.mode_file.expanduser()
        return self

    def seconds(
        self, key: Literal["keep_for", "keep_before", "link_within", "look_confirm_timeout"]
    ) -> float:
        return _duration(getattr(self, key), key)

    def neighbours_of(self, a: str, b: str) -> bool:
        if not self.neighbours:
            return True
        return b in self.neighbours.get(a, []) or a in self.neighbours.get(b, [])


class PresenceCameraConfig(StrictModel):
    """One camera the presence watch looks at (ADR-0051)."""

    # The camera's ring folder: `<--ring-dir>/<camera>/ring` for a collector with
    # --ring-dir; the clip folder's `ring/` is read too (a collector without it)
    ring: Path | None = None

    @model_validator(mode="after")
    def _check(self) -> PresenceCameraConfig:
        if self.ring is not None:
            self.ring = self.ring.expanduser()
        return self


class PresenceConfig(StrictModel):
    """A person who stands still near the house (ADR-0051, docs/presence.md).

    A camera records on motion, so a person who stops is in one short clip, then in
    nothing. After a clip of a camera in `cameras` in which the pre-filter saw a person,
    serve looks at that camera's ring every `every` at the place the person was last
    seen (the pre-filter's detector on a square around it). While someone is still at
    about that place, the camera's collector keeps the ring as clips of `chunk`; the
    stay ends after `empty_looks` looks in a row without them, or after `max_watch`. A
    stay of `judge_after` is judged: one kept clip, at most one per `rejudge_every`,
    with a line saying how long they stood. Off with no cameras (the default); needs the
    pre-filter's detector and a continuous collector with a ring and --serve-config."""

    cameras: dict[str, PresenceCameraConfig] = Field(default_factory=dict)
    every: str = "15s"
    empty_looks: int = Field(default=3, ge=2, le=10)
    max_watch: str = "20m"
    judge_after: str = "60s"
    rejudge_every: str = "5m"
    chunk: str = "60s"
    min_score: float = Field(default=0.35, ge=0.1, le=0.95)

    @model_validator(mode="after")
    def _check(self) -> PresenceConfig:
        _check_camera_names(list(self.cameras), "presence.cameras")
        every = _duration(self.every, "presence.every")
        if not 5 <= every <= 60:
            raise ValueError("presence.every must be from 5s to 60s")
        if not 60 <= _duration(self.max_watch, "presence.max_watch") <= 3600:
            raise ValueError("presence.max_watch must be from 1m to 1h")
        if _duration(self.judge_after, "presence.judge_after") < every:
            raise ValueError("presence.judge_after must be at least presence.every")
        if _duration(self.rejudge_every, "presence.rejudge_every") < 60:
            raise ValueError("presence.rejudge_every must be at least 1m")
        if not 20 <= _duration(self.chunk, "presence.chunk") <= 300:
            raise ValueError("presence.chunk must be from 20s to 5m")
        return self

    def seconds(
        self, key: Literal["every", "max_watch", "judge_after", "rejudge_every", "chunk"]
    ) -> float:
        return _duration(getattr(self, key), f"presence.{key}")


class AssistantConfig(StrictModel):
    """Questions to the bot in plain words, and the same tools over MCP (ADR-0017).

    The model is one of the judge's endpoints: `local` (understanding.vlm.local, the
    default: nothing leaves your network) or `cloud` (understanding.vlm.cloud: the question
    and the facts the tools return go to that vendor, never a face or a frame; names of
    the enrolled household only with its `share_identities`). With the anthropic preset
    Claude is asked with native tool use, and the local model answers when it cannot
    (ADR-0044). This is the default: the bot's /chat stores another choice."""

    enabled: bool = True
    backend: Literal["local", "cloud", "none"] = "local"
    max_calls_per_day: int = Field(default=300, ge=1)
    max_steps: int = Field(default=3, ge=1, le=6)  # tool rounds before it must answer
    timeout_s: float = Field(default=300, gt=0)  # one model call; a shared server queues


class DiscoveryConfig(StrictModel):
    """Looking for cameras on the home network from the web app (docs/cameras-in-the-app.md).

    Only private networks are ever scanned, only when someone presses the button, and only
    a handful of camera ports per address. `exclude` lists addresses that must never be
    touched (a work computer, a NAS); `VIDETTE_DISCOVERY_EXCLUDE` (comma-separated) and the
    file `~/.config/vidette/discovery-exclude` (one address per line) add to it."""

    enabled: bool = True
    exclude: list[str] = Field(default_factory=list)

    @field_validator("exclude")
    @classmethod
    def _addresses(cls, value: list[str]) -> list[str]:
        import ipaddress

        for item in value:
            try:
                ipaddress.ip_network(item, strict=False)
            except ValueError:
                raise ValueError(
                    f"managed_cameras.discovery.exclude: '{item}' is not an IP address or a "
                    "network like 192.0.2.0/28"
                ) from None
        return value


class ManagedCamerasConfig(StrictModel):
    """Cameras added from the web app: Vidette records their motion clips itself and keeps
    the recorder running (docs/cameras-in-the-app.md). The list lives in the database;
    this section only says where the footage goes and how much room it may take."""

    # Where each camera's clips go (`<dir>/<camera>`); default: `<storage.media_dir>/cameras`.
    dir: Path | None = None
    max_size: str = "15GB"  # per camera; the oldest clips nothing needs make room
    min_free: str = "10GB"  # recording stops below this much free disk
    ring_size: str = "1GB"  # per camera: the last minutes kept to cut clips out of
    # The rings on a disk of their own, `<ring_dir>/<camera>/`: a RAM disk, so the stream
    # that passes through them never touches the SSD (ADR-0035). None: in each camera's
    # folder. Size the RAM disk for every camera's ring_size plus a few clips being cut.
    ring_dir: Path | None = None
    early: str = "8s"  # judge the first seconds of a clip while it is still recorded
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)

    @model_validator(mode="after")
    def _check(self) -> ManagedCamerasConfig:
        from vidette.units import parse_size

        for key in ("max_size", "min_free", "ring_size"):
            try:
                parse_size(getattr(self, key))
            except ValueError as exc:
                raise ValueError(f"managed_cameras.{key}: {exc}") from None
        _duration(self.early, "managed_cameras.early")
        return self


class ArchiveEarlyConfig(StrictModel):
    """An archive run before a clip folder is full (ADR-0039): `vidette serve` looks at the
    clip folders every minute and runs the archive at once, any time of day, when one of
    them holds `high_water` of its collector's `--max-size`, when its disk has less than
    the collector's `--min-free` plus `disk_margin` free, or when its collector lost a clip
    since the last run. After the copy, clips with a verified copy that nothing else keeps
    go, oldest first, until the folder is down to `low_water` (and the disk back above the
    floor plus twice the margin): those older than `keep_local` first, younger ones only
    while room is still needed."""

    enabled: bool = True
    high_water: float = Field(default=0.80, gt=0, lt=1)  # share of the collector's --max-size
    low_water: float = Field(default=0.70, gt=0, lt=1)  # making room goes down to this share
    disk_margin: str = "5GB"  # above the collectors' --min-free floor
    every: str = "30m"  # at most one early run this often, counted from the last run's start

    @model_validator(mode="after")
    def _check(self) -> ArchiveEarlyConfig:
        from vidette.units import parse_size

        if self.low_water >= self.high_water:
            raise ValueError("archive.early.low_water must be below archive.early.high_water")
        try:
            parse_size(self.disk_margin)
        except ValueError as exc:
            raise ValueError(f"archive.early.disk_margin: {exc}") from None
        _duration(self.every, "archive.early.every")
        return self


class ArchiveConfig(StrictModel):
    """Off-site copies of the collected clips (ADR-0035, docs/archive.md): each clip,
    encrypted on this machine with `age`, goes to an SSH host or a folder (a NAS, a USB
    disk), at night and at a capped rate; the copies are kept `keep_days`. Only the
    ciphertext leaves: the private key never does. On vacation (`vidette archive
    vacation on`, the bot's /vacation) nothing is deleted, here or there, and the copy runs
    every `vacation_every`."""

    enabled: bool = False
    # "user@host:path" (path relative to the remote home), "ssh://user@host:port/path", or
    # a local folder. Only standard tools are used there: sh, mkdir, cat, mv, rm, find, du,
    # df and sha256sum (or shasum).
    target: str | None = None
    ssh_options: list[str] = Field(default_factory=list)  # e.g. ["-i", "~/.ssh/archive"]
    encrypt: bool = True  # age (https://age-encryption.org); false only for a trusted disk
    recipient: str | None = None  # the age public key, "age1…"
    recipient_file: Path | None = None  # …or a file with it (age-keygen -y key > file)
    identity_file: Path | None = None  # the private key, for `vidette archive restore`
    age: str = "age"  # the age binary (name or path)
    keep_days: int = Field(default=7, ge=1, le=3650)  # by the clip's day
    max_size: str | None = None  # a cap on the archive: the oldest days go first
    min_free: str = "20GB"  # nothing is sent while the target has less free than this
    # Local clips older than this go once their copy is verified and nothing else keeps
    # them (labels, alerts, marks: the same rules as --prune-oldest; a clip kept only near
    # an alert goes too, one kept for faces gives up its video, ADR-0040). "forever":
    # the collectors' caps alone decide, as without an archive.
    keep_local: str = "forever"
    window: str = "01:00-07:00"  # local time; may wrap midnight
    bandwidth: str = "3MB"  # bytes per second the copy may use
    vacation_every: str = "1h"
    vacation_bandwidth: str = "1MB"  # on vacation, outside the window
    settle: str = "30m"  # clips younger than this wait for the next run
    # The folders to copy; default: every clip folder (`clip_folders`) and every camera
    # added from the web app.
    datasets: list[Path] = Field(default_factory=list)
    # A run before a folder is full, any time of day (ADR-0039).
    early: ArchiveEarlyConfig = Field(default_factory=ArchiveEarlyConfig)

    @model_validator(mode="after")
    def _check(self) -> ArchiveConfig:
        from vidette.units import parse_size

        if self.enabled and not self.target:
            raise ValueError("archive.enabled needs archive.target (user@host:path or a folder)")
        if self.enabled and self.encrypt and not (self.recipient or self.recipient_file):
            raise ValueError(
                "archive.encrypt needs archive.recipient (an age public key, age1…) or "
                "archive.recipient_file; create a key pair with `vidette archive keygen`"
            )
        if self.recipient is not None and not re.fullmatch(r"age1[0-9a-z]{58}", self.recipient):
            raise ValueError("archive.recipient must be an age public key (age1… 62 characters)")
        for key in ("min_free", "bandwidth", "vacation_bandwidth", "max_size"):
            value = getattr(self, key)
            if value is None:
                continue
            try:
                parse_size(value)
            except ValueError as exc:
                raise ValueError(f"archive.{key}: {exc}") from None
        if self.keep_local != "forever":
            _duration(self.keep_local, "archive.keep_local")
        for key in ("vacation_every", "settle"):
            _duration(getattr(self, key), f"archive.{key}")
        window_minutes(self.window, "archive.window")
        return self


class VidetteConfig(StrictModel):
    server: ServerConfig = ServerConfig()
    storage: StorageConfig = StorageConfig()
    frigate: FrigateConfig | None = None
    clip_folders: list[ClipFolderConfig] = Field(default_factory=list)
    managed_cameras: ManagedCamerasConfig = Field(default_factory=ManagedCamerasConfig)
    understanding: UnderstandingConfig = UnderstandingConfig()
    policies: list[PolicyConfig] = Field(default_factory=list)
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)
    people: PeopleConfig = Field(default_factory=PeopleConfig)
    notifications: NotificationsConfig = NotificationsConfig()
    cross_camera: CrossCameraConfig = Field(default_factory=CrossCameraConfig)
    incident: IncidentConfig = Field(default_factory=IncidentConfig)
    presence: PresenceConfig = Field(default_factory=PresenceConfig)
    alarm: AlarmConfig = Field(default_factory=AlarmConfig)
    archive: ArchiveConfig = Field(default_factory=ArchiveConfig)
    assistant: AssistantConfig = Field(default_factory=AssistantConfig)
    integrations: IntegrationsConfig = IntegrationsConfig()
    telemetry: TelemetryConfig = TelemetryConfig()

    @model_validator(mode="before")
    @classmethod
    def _v01_sections(cls, data: object) -> object:
        """Name the v0.1 NVR section instead of a bare 'extra inputs' error."""
        if isinstance(data, dict) and "cameras" in data:
            raise ValueError(
                "cameras: this is a v0.1 NVR section; since v0.2 Vidette reads cameras from "
                "Frigate (docs/architecture/adr/0009-intent-layer-over-frigate.md); configure "
                "them in Frigate, delete this section and add a `frigate:` section instead"
            )
        return data

    @model_validator(mode="after")
    def _cross_references(self) -> VidetteConfig:
        watched = None if self.frigate is None else self.frigate.cameras
        if isinstance(watched, list):
            watched = [*watched, *(folder.camera for folder in self.clip_folders)]
        names: set[str] = set()
        for policy in self.policies:
            if policy.name in names:
                raise ValueError(f"policy name '{policy.name}' is used twice")
            names.add(policy.name)
            if policy.cameras == "all":
                continue
            _check_camera_names(policy.cameras, f"policy '{policy.name}'")
            if isinstance(watched, list):
                for camera in policy.cameras:
                    if camera not in watched:
                        raise ValueError(
                            f"policy '{policy.name}' references camera '{camera}', which is "
                            "not in frigate.cameras (or a clip folder); add it there or use "
                            "cameras: all"
                        )
        known = {
            name
            for policy in self.policies
            for name in [*policy.levels, *policy.scenario_configs()]
        }
        unknown = [name for name in self.calibration.protect if name not in known]
        if unknown:
            raise ValueError(
                f"calibration.protect names {unknown}, which no policy has as a level or a "
                "scenario; use the names written under policies: levels"
            )
        for rule in self.notifications.rules:
            for channel in rule.channels:
                if channel not in self.notifications.channels:
                    raise ValueError(
                        f"notification rule '{rule.when}' references unknown channel '{channel}'"
                    )
        folders = {folder.camera for folder in self.clip_folders}
        stray = sorted(set(self.presence.cameras) - folders)
        if stray:
            raise ValueError(
                f"presence.cameras names {stray}, which no clip folder has as its camera; the "
                "presence watch starts from a clip folder's clips and reads that camera's ring"
            )
        if self.presence.cameras and not self.understanding.triage.enabled:
            raise ValueError(
                "presence.cameras needs the pre-filter's detector: set "
                "understanding.triage.enabled: true (docs/prefilter.md)"
            )
        unreachable = [
            c for c in self.alarm.cameras if c not in self.understanding.camera_ai.cameras
        ]
        if unreachable:
            raise ValueError(
                f"alarm.cameras names {unreachable}, which understanding.camera_ai.cameras "
                "does not list; the alarm reaches a camera by its address and credentials there"
            )
        telegram = self.notifications.telegram
        # free text a model writes follows the bot's language unless set on its own
        if self.understanding.vlm.language is None and telegram and telegram.language != "en":
            self.understanding.vlm.language = BOT_LANGUAGE_NAMES[telegram.language]
        return self

    @property
    def asks_over_budget(self) -> bool:
        """`understanding.vlm.cloud.on_budget: ask` in force: a cap to cross and a bot that
        can ask the owner (ADR-0028); otherwise crossing the cap stops the cloud."""
        cloud = self.understanding.vlm.cloud
        telegram = self.notifications.telegram
        return (
            cloud is not None
            and cloud.on_budget == "ask"
            and cloud.max_usd_per_day is not None
            and telegram is not None
            and telegram.enabled
            and bool(telegram.allowed_chats)
        )

    def watched_cameras(self) -> list[str] | None:
        """Explicit Frigate camera list, or None for `all` / no Frigate configured."""
        if self.frigate is None or self.frigate.cameras == "all":
            return None
        return list(self.frigate.cameras)


# --- honesty: designed-but-not-implemented warnings -------------------------------------------


_DECIDES_SAYS = {
    "either": "an alert from either one goes out, with both opinions",
    "cloud": "the cloud's verdict stands",
    "local": "the local model's verdict stands",
}


def designed_feature_warnings(config: VidetteConfig) -> list[str]:
    """One warning per configured feature that is not working yet, with where it lands.

    Keep in sync with ROADMAP.md — the point is that `vidette validate` never lets a config
    silently pretend. Remove entries as features ship.
    """
    warnings: list[str] = []
    if config.frigate is None and not config.clip_folders:
        warnings.append(
            "no incident source: configure frigate: (docs/frigate.md) or clip_folders: "
            "(docs/clip-folders.md). Vidette starts, but receives no incidents"
        )
    if config.server.auth.mode is AuthMode.none:
        warnings.append(
            "server.auth.mode=none disables authentication — acceptable only on a trusted "
            "LAN/kiosk; a permanent UI banner will remind you"
        )
    vlm = config.understanding.vlm
    if vlm.cloud is not None:
        warnings.append(
            f"understanding.vlm.cloud: when the cloud backend is selected, frames from your "
            f"cameras are sent to {vlm.cloud.vendor} ({vlm.cloud.resolved_base_url})"
        )
        if not vlm.cloud.prices.is_set:
            warnings.append(
                "understanding.vlm.cloud.prices: not set, so reports show the cloud judge's "
                "cost as unknown; copy your provider's prices (docs/vlm.md)"
            )
        if vlm.cloud.api == "anthropic":
            warnings += _anthropic_warnings(vlm.cloud)
        if vlm.cloud.on_budget == "ask" and not config.asks_over_budget:
            warnings.append(
                "understanding.vlm.cloud.on_budget: ask needs the Telegram bot "
                "(notifications.telegram) to ask; without it the cloud stops at "
                "max_usd_per_day as with on_budget: stop"
            )
        warnings += _share_warnings(config)
    route = config.understanding.judge
    if route.two_judges and vlm.cloud is not None:
        both = (
            "the local model judges them too, in its own time"
            if route.mode == "compare"
            else ("the local model judges every other clip")
        )
        warnings.append(
            f"understanding.judge.mode: {route.mode} sends the frames of clips with "
            f"{', '.join(route.candidates)} to {vlm.cloud.vendor}; {both}; "
            + ("" if vlm.cloud.share_identities else "names of known people never go; ")
            + f"when the two disagree, {_DECIDES_SAYS[route.decides]} (docs/cloud-judge.md)"
        )
        if not config.understanding.triage.enabled:
            warnings.append(
                f"understanding.judge.mode: {route.mode} needs understanding.triage to tell "
                "candidates; without it the cloud only checks the local model's alerts"
            )
    if config.policies and vlm.backend is VlmBackend.none:
        warnings.append(
            "policies: understanding.vlm.backend is none, so incidents stay 'observed' and "
            "nothing is notified until a backend is selected here or on the System page; "
            "measure a policy first with `vidette eval` (docs/vlm.md)"
        )
    if not config.policies:
        warnings.append("policies: none configured, so no incident is ever judged or notified")
    if config.people.enabled and not config.people.dir.is_dir():
        warnings.append(
            f"people.dir {config.people.dir} does not exist yet; add someone with "
            "`vidette people add NAME PHOTO…` or on the People page (docs/people.md)"
        )
    telegram = config.notifications.telegram
    if telegram is not None and telegram.enabled:
        if telegram.recipients == "first" and len(telegram.allowed_chats) > 1:
            warnings.append(
                "notifications.telegram.recipients: first, so alerts and digests go to the "
                "first allowed chat only (a trial run); set all when the others agreed"
            )
        if config.assistant.enabled and config.assistant.backend == "cloud":
            cloud = config.understanding.vlm.cloud
            where = "the cloud backend" if cloud is None else f"{cloud.vendor}"
            names = (
                "the enrolled household's names (share_identities), never a face or a frame"
                if cloud is not None and cloud.share_identities
                else "never a name, a face or a frame"
            )
            warnings.append(
                f"assistant.backend: cloud sends questions asked in Telegram and the facts the "
                f"tools find (times, cameras, what the judge said, identity numbers; {names}) "
                f"to {where}"
            )
        removed = [k for k in ("digest_every", "digest_settle") if getattr(telegram, k)]
        if removed:
            warnings.append(
                f"notifications.telegram.{', '.join(removed)}: no longer used (there is no "
                "hourly digest any more); the day's digest goes out at digest_at (21:00) "
                "when it has something to say, and on request. Delete the key"
            )
        if telegram.names:
            warnings.append(
                "notifications.telegram.names: true sends the names of recognized people to "
                "Telegram's servers with each alert (docs/telegram.md#privacy)"
            )
    unless_known = [
        p.name
        for p in config.policies
        if any(level.wake is Wake.unless_known for level in p.levels.values())
    ]
    if unless_known and not config.people.enabled:
        warnings.append(
            f"policies {unless_known}: wake: unless_known cannot tell known people while "
            "people.enabled is false, so those levels wake everyone (except in quiet hours)"
        )
    quiet = [p.name for p in config.policies if p.known_people == "quiet"]
    if quiet and not config.people.enabled:
        warnings.append(
            f"policies {quiet}: known_people: quiet has no effect while people.enabled is false"
        )
    if config.people.track_unknown and not config.people.enabled:
        warnings.append(
            "people.track_unknown has no effect while people.enabled is false (the face "
            "check finds the faces it tracks)"
        )
    elif config.people.track_unknown:
        warnings.append(
            "people.track_unknown keeps face embeddings and crops of people who never agreed "
            f"to it, for {config.people.identities.retention_days} days, in "
            f"{config.people.identities.dir}; check the rules where you live "
            "(docs/people.md#privacy-and-the-law)"
        )
    recurring = [p.name for p in config.policies if p.recurrence is not None]
    if recurring and not (config.people.enabled and config.people.track_unknown):
        warnings.append(
            f"policies {recurring}: recurrence has no effect while people.enabled or "
            "people.track_unknown is false"
        )
    warnings += _vehicle_warnings(config)
    warnings += _preference_warnings(config)
    return warnings


def _preference_warnings(config: VidetteConfig) -> list[str]:
    """What the household's examples send and change (ADR-0033)."""
    settings = config.understanding.preferences
    if not settings.enabled:
        return []
    found = []
    cloud = config.understanding.vlm.cloud
    judges_in_cloud = config.understanding.judge.two_judges or (
        config.understanding.vlm.backend is VlmBackend.cloud
    )
    if cloud is not None and judges_in_cloud and settings.cloud_chars:
        found.append(
            f"understanding.preferences: with every clip the cloud judge judges, {cloud.vendor} "
            f"is sent up to {settings.cloud_chars} characters of the judge's own descriptions "
            "of alerts you rated (no image, no name, no plate)"
        )
    if settings.suggest and config.notifications.telegram is None:
        found.append(
            "understanding.preferences.suggest: suggestions are proposed in Telegram; without "
            "notifications.telegram none is made (the examples still work)"
        )
    if not settings.lower:
        found.append(
            "understanding.preferences.lower is false: the judges' answer is kept on each "
            "event, no alert goes to the digest because of it"
        )
    return found


def _vehicle_warnings(config: VidetteConfig) -> list[str]:
    """What the household's vehicles change and send (ADR-0032), and when nothing."""
    vehicles = config.understanding.household.vehicles
    ruled = [p.name for p in config.policies if p.household_vehicles is not None]
    found: list[str] = []
    if ruled and not vehicles:
        found.append(
            f"policies {ruled}: household_vehicles has no effect while "
            "understanding.household.vehicles is empty"
        )
    if not vehicles:
        return found
    if not ruled:
        found.append(
            "understanding.household.vehicles: the judges are told about them and say which "
            "one a person is at, but no policy has household_vehicles, so no verdict changes"
        )
    elif not config.people.enabled and any(
        p.household_vehicles and p.household_vehicles.household for p in config.policies
    ):
        found.append(
            f"policies {ruled}: household_vehicles.household needs the face check "
            "(people.enabled); without it everyone at a household vehicle is a stranger"
        )
    for vehicle in vehicles:
        if vehicle.reference is not None and not vehicle.reference.is_file():
            found.append(
                f"understanding.household.vehicles '{vehicle.id}': reference "
                f"{vehicle.reference} does not exist; no photo of it is sent"
            )
    cloud = config.understanding.vlm.cloud
    if cloud is not None:
        if cloud.share_identities:
            photos = sum(1 for v in vehicles if v.reference is not None)
            what = f"their descriptions, plates and {photos} reference photo(s)"
        else:
            what = "their descriptions (never a plate or a photo: share_identities is off)"
        found.append(
            f"understanding.household.vehicles: with every clip of their cameras the cloud "
            f"judge judges, {cloud.vendor} is sent {what} (docs/cloud-judge.md)"
        )
    return found


def _share_warnings(config: VidetteConfig) -> list[str]:
    """What the opt-in `share_identities` sends (ADR-0029), and when it has nothing to."""
    cloud = config.understanding.vlm.cloud
    if cloud is None or not cloud.share_identities:
        return []
    faces = (
        f"up to {cloud.reference_faces} reference face crop(s) of each (6 in all)"
        if cloud.reference_faces
        else "no face crop (reference_faces: 0)"
    )
    found = [
        f"understanding.vlm.cloud.share_identities: with every clip the cloud judge judges, "
        f"{cloud.vendor} is sent the names of the people enrolled in {config.people.dir} "
        f"and {faces}; never a stranger's identity, an embedding or a whole photo "
        "(docs/cloud-judge.md)"
    ]
    if not config.people.enabled:
        found.append(
            "understanding.vlm.cloud.share_identities: people.enabled is false, so there "
            "is nobody to share and the cloud judge hears no name"
        )
    return found


def _anthropic_warnings(cloud: CloudVlmConfig) -> list[str]:
    """What stands between the anthropic preset and its first answer; none is an error:
    without a key or the SDK the cloud judge falls back to the local one."""
    import importlib.util

    found: list[str] = []
    if importlib.util.find_spec("anthropic") is None:
        found.append(
            "understanding.vlm.cloud: preset anthropic needs the Anthropic SDK: install "
            "`vidette[anthropic]` (uv sync --extra anthropic); until then it is never called"
        )
    has_env = bool(os.environ.get(ANTHROPIC_KEY_ENV))
    key_file = cloud.api_key_file
    if cloud.api_key is None and key_file is None and not has_env:
        found.append(
            "understanding.vlm.cloud: no API key yet (api_key_file, api_key or "
            f"${ANTHROPIC_KEY_ENV}); the cloud judge is skipped until one exists"
        )
    elif cloud.api_key is None and key_file is not None:
        if not key_file.is_file():
            found.append(
                f"understanding.vlm.cloud.api_key_file {key_file} does not exist yet; the "
                "cloud judge is skipped until it does"
            )
        elif key_file.stat().st_mode & 0o077:
            found.append(
                f"understanding.vlm.cloud.api_key_file {key_file} can be read by other users; "
                f"chmod 600 {key_file}"
            )
    return found


# --- loading ----------------------------------------------------------------------------------

_ENV_REF_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")


def _interpolate_node(node: object, env: Mapping[str, str], missing: set[str]) -> object:
    """Replace ${VAR} inside string *values* of the parsed tree (never inside comments/keys)."""
    if isinstance(node, str):

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in env:
                missing.add(name)
                return match.group(0)
            return env[name]

        return _ENV_REF_RE.sub(replace, node)
    if isinstance(node, dict):
        return {key: _interpolate_node(value, env, missing) for key, value in node.items()}
    if isinstance(node, list):
        return [_interpolate_node(item, env, missing) for item in node]
    return node


def _format_validation_error(error: ValidationError) -> list[str]:
    messages = []
    for issue in error.errors():
        location = ".".join(str(part) for part in issue["loc"]) or "<root>"
        messages.append(f"{location}: {issue['msg']}")
    return messages


class ValidationReport(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _load_from_text(
    text: str, env: Mapping[str, str] | None
) -> tuple[VidetteConfig | None, ValidationReport]:
    resolved_env: Mapping[str, str] = os.environ if env is None else env
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, ValidationReport(valid=False, errors=[f"not valid YAML: {exc}"])
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        return None, ValidationReport(valid=False, errors=["top level must be a mapping"])

    missing: set[str] = set()
    interpolated = _interpolate_node(raw, resolved_env, missing)
    if missing:
        return None, ValidationReport(
            valid=False,
            errors=[
                "missing environment variables referenced in config: "
                + ", ".join(sorted(missing))
                + " — set them in the container environment or an .env file"
            ],
        )
    try:
        config = VidetteConfig.model_validate(interpolated)
    except ValidationError as exc:
        return None, ValidationReport(valid=False, errors=_format_validation_error(exc))
    return config, ValidationReport(valid=True, warnings=designed_feature_warnings(config))


def validate_config_text(text: str, env: Mapping[str, str] | None = None) -> ValidationReport:
    """Validate raw YAML text; never raises — returns a report suitable for CLI/API display."""
    return _load_from_text(text, env)[1]


def load_config_with(
    path: Path, overrides: Mapping[str, object], env: Mapping[str, str] | None = None
) -> tuple[VidetteConfig, list[str]]:
    """A config file with some keys replaced, `{"understanding.triage.enabled": False}`
    (dotted paths, created as needed): what a tool measures a variant with, without
    editing the file. Raises ConfigError like `load_config`."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config {path}: top level must be a mapping")
    for dotted, value in overrides.items():
        node: dict[str, object] = raw
        *parents, leaf = dotted.split(".")
        for key in parents:
            child = node.get(key)
            if not isinstance(child, dict):
                child = {}
                node[key] = child
            node = child
        node[leaf] = value
    config, report = _load_from_text(yaml.safe_dump(raw, allow_unicode=True), env)
    if config is None:
        errors = "\n  - ".join(report.errors)
        raise ConfigError(f"config {path} with overrides is invalid:\n  - {errors}")
    return config, report.warnings


def load_config(
    path: Path, env: Mapping[str, str] | None = None
) -> tuple[VidetteConfig, list[str]]:
    """Load and validate a config file; raises ConfigError with actionable messages."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc
    config, report = _load_from_text(text, env)
    if config is None:
        raise ConfigError(f"config {path} is invalid:\n  - " + "\n  - ".join(report.errors))
    return config, report.warnings
