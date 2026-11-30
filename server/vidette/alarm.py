"""The alarm (ADR-0047, docs/telegram.md#the-alarm): the siren and the spotlight of every
alarm camera at once, switched on from the bot after a confirmation and left on until
someone switches them off.

    on  ─▶ each camera at once: its spotlight's settings read (to put back), the
           spotlight on, the siren on in its manual mode; a camera that cannot be reached
           is said so, the others go on
    on, later ─▶ every `alarm.keep_on_every` the cameras are told again (a firmware that
           stops a manual siren after a while starts it again); the bot reminds every
           `alarm.remind_every`
    off ─▶ each camera: the siren off, the spotlight's settings put back

The state is kept in the database (`alarm.state`): a restart of the service finds the
alarm on, tells the cameras again and shows the off button again. Who switched it and
when is kept with it, and the last switches in `alarm.log`. Tests never reach a real
camera: they use `AlarmCamera` stubs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from vidette.cameraai.reolink import CameraApiError, ReolinkApi, credentials_from_file
from vidette.core.config import CameraAiCamera, VidetteConfig

logger = logging.getLogger(__name__)

STATE_KEY = "alarm.state"
LOG_KEY = "alarm.log"
LOG_KEEP = 50  # switches kept in `alarm.log`


class AlarmCamera(Protocol):
    """What the alarm needs of a camera."""

    async def abilities(self) -> tuple[bool, bool]: ...  # (siren, spotlight)

    async def light(self) -> dict[str, Any]: ...  # the spotlight's settings, to put back

    async def set_light(self, on: bool, before: Mapping[str, Any] | None) -> None: ...

    async def set_siren(self, on: bool) -> None: ...

    async def aclose(self) -> None: ...


class ReolinkAlarmCamera:
    """A Reolink camera through its HTTP API (vidette.cameraai.reolink)."""

    def __init__(self, settings: CameraAiCamera) -> None:
        self._settings = settings
        self._api: ReolinkApi | None = None

    def _client(self) -> ReolinkApi:
        if self._api is None:
            s = self._settings
            credentials = credentials_from_file(
                s.credentials_file, username_key=s.username_key, password_key=s.password_key
            )
            self._api = ReolinkApi(
                s.host, credentials, port=s.port, https=s.https, verify=s.verify_tls
            )
        return self._api

    async def abilities(self) -> tuple[bool, bool]:
        return await self._client().abilities(self._settings.channel)

    async def light(self) -> dict[str, Any]:
        return await self._client().white_led(self._settings.channel)

    async def set_light(self, on: bool, before: Mapping[str, Any] | None) -> None:
        api, channel = self._client(), self._settings.channel
        if on:
            await api.set_white_led(state=1, channel=channel)
            return
        old = before or {}

        def number(key: str) -> int | None:
            value = old.get(key)
            return int(value) if isinstance(value, int | float) else None

        await api.set_white_led(
            state=number("state") or 0, channel=channel, mode=number("mode"),
            bright=number("bright"),
        )  # fmt: skip

    async def set_siren(self, on: bool) -> None:
        await self._client().siren(on, self._settings.channel)

    async def aclose(self) -> None:
        if self._api is not None:
            await self._api.aclose()
            self._api = None


@dataclass
class Outcome:
    """What one camera did: True done, False failed, None it has no such thing."""

    camera: str
    siren: bool | None = None
    light: bool | None = None
    error: str | None = None  # why it failed, safe to show (no address, no password)


@dataclass
class AlarmState:
    on: bool = False
    since: float = 0.0  # when it was switched on
    by: str = ""  # who switched it on (the Telegram first name)
    chat: int | None = None  # from which chat
    off_at: float = 0.0
    off_by: str = ""
    before: dict[str, dict[str, Any]] = field(default_factory=dict)  # spotlight settings
    outcomes: list[dict[str, Any]] = field(default_factory=list)  # of the last switch
    messages: dict[str, list[int]] = field(default_factory=dict)  # chat → status messages
    reminded_at: float = 0.0
    kept_at: float = 0.0  # the cameras were last told

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | None) -> AlarmState:
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
        except ValueError:
            return cls()
        if not isinstance(data, dict):
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        try:
            return cls(**known)
        except TypeError:
            return cls()


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


def _why(exc: BaseException) -> str:
    """A short reason, in the bot's language, without the camera's address."""
    from vidette.telegram.i18n import t

    text = str(exc)
    if "cannot reach" in text or "HTTP" in text:
        return t("alarm.why_unreachable")
    if "login" in text:
        return t("alarm.why_login")
    if "not support" in text:
        return t("alarm.why_unsupported")
    return t("alarm.why_refused")


class Alarm:
    """The alarm's state and the cameras' switches. One switch at a time."""

    def __init__(
        self,
        cameras: Mapping[str, AlarmCamera],
        db: MetaStore,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.cameras = dict(cameras)
        self.db = db
        self._clock = clock
        self.state = AlarmState()
        self._abilities: dict[str, tuple[bool, bool]] = {}
        self._lock = asyncio.Lock()

    @classmethod
    def from_config(cls, config: VidetteConfig, db: MetaStore) -> Alarm | None:
        if not config.alarm.cameras:
            return None
        cameras: dict[str, AlarmCamera] = {
            name: ReolinkAlarmCamera(config.understanding.camera_ai.cameras[name])
            for name in config.alarm.cameras
        }
        return cls(cameras, db)

    @property
    def on(self) -> bool:
        return self.state.on

    async def load(self) -> AlarmState:
        self.state = AlarmState.from_json(await self.db.get_meta(STATE_KEY))
        return self.state

    async def save(self) -> None:
        await self.db.set_meta(STATE_KEY, self.state.to_json())

    async def _log(self, action: str, who: str, chat: int | None, outcomes: list[Outcome]) -> None:
        try:
            history = json.loads(await self.db.get_meta(LOG_KEY) or "[]")
        except ValueError:
            history = []
        if not isinstance(history, list):
            history = []
        history.append(
            {"at": self._clock(), "action": action, "by": who, "chat": chat,
             "cameras": [asdict(o) for o in outcomes]}
        )  # fmt: skip
        await self.db.set_meta(LOG_KEY, json.dumps(history[-LOG_KEEP:], ensure_ascii=False))
        logger.info(
            "alarm %s from chat %s: %s", action, chat,
            ", ".join(f"{o.camera} siren={o.siren} light={o.light}" for o in outcomes),
        )  # fmt: skip

    async def abilities(self, camera: str) -> tuple[bool, bool]:
        """(siren, spotlight) of a camera, asked once (a read); unreachable: asked again
        next time. Raises CameraApiError."""
        known = self._abilities.get(camera)
        if known is None:
            known = await self.cameras[camera].abilities()
            self._abilities[camera] = known
        return known

    async def _switch_one(self, camera: str, on: bool, *, again: bool = False) -> Outcome:
        device = self.cameras[camera]
        outcome = Outcome(camera)
        try:
            siren, light = await self.abilities(camera)
        except (CameraApiError, OSError) as exc:
            outcome.error = _why(exc)
            outcome.siren = outcome.light = False
            return outcome

        async def lamp() -> None:
            try:
                if on and not again:
                    self.state.before[camera] = await device.light()
                await device.set_light(on, None if on else self.state.before.get(camera))
                outcome.light = True
            except (CameraApiError, OSError) as exc:
                outcome.light, outcome.error = False, _why(exc)

        async def sound() -> None:
            try:
                await device.set_siren(on)
                outcome.siren = True
            except (CameraApiError, OSError) as exc:
                outcome.siren, outcome.error = False, _why(exc)

        # on: the light, then the siren; off: the siren first, the noise stops at once
        steps = [(light, lamp), (siren, sound)] if on else [(siren, sound), (light, lamp)]
        for has, step in steps:
            if has:
                await step()
        return outcome

    async def _switch(self, on: bool, *, again: bool = False) -> list[Outcome]:
        outcomes = await asyncio.gather(
            *(self._switch_one(camera, on, again=again) for camera in self.cameras)
        )
        return list(outcomes)

    async def switch_on(self, who: str, chat: int | None) -> list[Outcome] | None:
        """Every camera's siren and spotlight on; None when the alarm was on already."""
        async with self._lock:
            if self.state.on:
                return None
            now = self._clock()
            self.state = AlarmState(on=True, since=now, by=who, chat=chat, kept_at=now,
                                    reminded_at=now)  # fmt: skip
            await self.save()  # on before the cameras are: a restart puts it right
            outcomes = await self._switch(True)
            self.state.outcomes = [asdict(o) for o in outcomes]
            await self.save()
            await self._log("on", who, chat, outcomes)
            return outcomes

    async def switch_off(self, who: str, chat: int | None) -> list[Outcome] | None:
        """Every camera's siren off and spotlight put back; None when it was off."""
        async with self._lock:
            if not self.state.on:
                return None
            outcomes = await self._switch(False)
            self.state.on = False
            self.state.off_at = self._clock()
            self.state.off_by = who
            self.state.outcomes = [asdict(o) for o in outcomes]
            await self.save()
            await self._log("off", who, chat, outcomes)
            return outcomes

    async def keep_on(self) -> list[Outcome]:
        """While on: the cameras told again (after a restart, and every keep_on_every)."""
        async with self._lock:
            if not self.state.on:
                return []
            outcomes = await self._switch(True, again=True)
            self.state.kept_at = self._clock()
            await self.save()
            return outcomes

    async def aclose(self) -> None:
        for device in self.cameras.values():
            try:
                await device.aclose()
            except (CameraApiError, OSError) as exc:
                logger.debug("alarm camera close: %s", exc)
