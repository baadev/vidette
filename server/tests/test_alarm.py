"""The alarm (ADR-0047): the cameras' sirens and spotlights from the bot, until switched off.
Nothing here reaches a real camera: the client is tested against a stub /api.cgi, the
alarm against stub cameras, the bot through its fake Telegram."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_camera_ai import StubCamera
from test_telegram import ALERTS, MEMBER, OWNER, alert, bot, event

from vidette.alarm import Alarm, AlarmState, Outcome
from vidette.cameraai.reolink import CameraApiError
from vidette.core.config import VidetteConfig
from vidette.db import Database

# --- the camera's commands ------------------------------------------------------------------


class AlarmStubCamera(StubCamera):
    """The stub /api.cgi with GetAbility, the spotlight and the siren."""

    def __init__(self) -> None:
        super().__init__()
        self.bodies: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        cmd = request.url.params["cmd"]
        body = json.loads(request.content)[0]
        if cmd not in ("Login", "Logout"):
            self.bodies.append(body)
        if cmd == "GetAbility" and request.url.params.get("token") == f"tok{self.tokens}":
            self.calls.append(cmd)
            chn = {"supportAudioAlarm": {"permit": 6, "ver": 1}, "ledControl": {"permit": 6},
                   "floodLight": {"permit": 0}}  # fmt: skip
            return self._ok(cmd, {"Ability": {"abilityChn": [chn]}})
        if cmd == "GetWhiteLed" and request.url.params.get("token") == f"tok{self.tokens}":
            self.calls.append(cmd)
            return self._ok(cmd, {"WhiteLed": {"channel": 0, "mode": 0, "state": 0, "bright": 85}})
        if cmd in ("SetWhiteLed", "AudioAlarmPlay") and request.url.params.get("token"):
            self.calls.append(cmd)
            return self._ok(cmd, {"rspCode": 200})
        return super().handle(request)


async def test_the_client_reads_abilities_and_sends_the_manual_siren_and_the_light() -> None:
    camera = AlarmStubCamera()
    api = camera.api()
    assert await api.abilities() == (True, True)
    assert (await api.white_led())["bright"] == 85
    await api.siren(True)
    await api.set_white_led(state=1)
    await api.siren(False)
    await api.set_white_led(state=0, mode=0, bright=85)
    wanted = ("AudioAlarmPlay", "SetWhiteLed")
    sent = [(b["cmd"], b["param"]) for b in camera.bodies if b["cmd"] in wanted]
    assert sent == [
        ("AudioAlarmPlay", {"alarm_mode": "manul", "manual_switch": 1, "channel": 0}),
        ("SetWhiteLed", {"WhiteLed": {"channel": 0, "state": 1}}),
        ("AudioAlarmPlay", {"alarm_mode": "manul", "manual_switch": 0, "channel": 0}),
        ("SetWhiteLed", {"WhiteLed": {"channel": 0, "state": 0, "mode": 0, "bright": 85}}),
    ]
    await api.aclose()


# --- the alarm ------------------------------------------------------------------------------


class FakeCamera:
    """A camera that only remembers what it was told."""

    def __init__(self, *, siren: bool = True, light: bool = True, down: bool = False) -> None:
        self.has = (siren, light)
        self.down = down
        self.siren_on = False
        self.light_on = False
        self.led = {"mode": 1, "state": 0, "bright": 60}
        self.told: list[str] = []

    async def abilities(self) -> tuple[bool, bool]:
        if self.down:
            raise CameraApiError("GetAbility: cannot reach the camera at 192.0.2.1: ConnectError")
        return self.has

    async def light(self) -> dict[str, Any]:
        return dict(self.led)

    async def set_light(self, on: bool, before: Mapping[str, Any] | None) -> None:
        self.light_on = on
        self.told.append(f"light {'on' if on else 'off'} {dict(before or {})}")

    async def set_siren(self, on: bool) -> None:
        self.siren_on = on
        self.told.append(f"siren {'on' if on else 'off'}")

    async def aclose(self) -> None:
        return None


class Meta:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.values.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.values[key] = value


async def test_on_switches_every_camera_and_off_puts_the_light_back() -> None:
    door, street = FakeCamera(), FakeCamera()
    meta = Meta()
    alarm = Alarm({"front_door": door, "street": street}, meta, clock=lambda: 1000.0)
    outcomes = await alarm.switch_on("Ada", OWNER)
    assert outcomes is not None and all(o.siren and o.light for o in outcomes)
    assert door.siren_on and door.light_on and street.siren_on and street.light_on
    assert alarm.on and alarm.state.by == "Ada" and alarm.state.since == 1000.0
    assert await alarm.switch_on("Bob", MEMBER) is None, "on already: nothing twice"
    off = await alarm.switch_off("Bob", MEMBER)
    assert off is not None and not door.siren_on and not door.light_on
    assert door.told[-1] == "light off {'mode': 1, 'state': 0, 'bright': 60}", "as before"
    assert alarm.state.off_by == "Bob" and not alarm.on
    assert await alarm.switch_off("Ada", OWNER) is None
    history = json.loads(meta.values["alarm.log"])
    assert [h["action"] for h in history] == ["on", "off"]
    assert [h["by"] for h in history] == ["Ada", "Bob"]


async def test_one_camera_down_the_other_still_sounds_and_it_is_said() -> None:
    door, street = FakeCamera(), FakeCamera(down=True)
    alarm = Alarm({"front_door": door, "street": street}, Meta())
    outcomes = await alarm.switch_on("Ada", OWNER)
    assert outcomes is not None
    by = {o.camera: o for o in outcomes}
    assert by["front_door"].siren and by["front_door"].light
    assert by["street"].siren is False and by["street"].error == "камера не отвечает"
    assert "192.0.2.1" not in json.dumps(alarm.state.outcomes), "no address in what is shown"
    assert door.siren_on and alarm.on


async def test_a_camera_without_a_siren_only_gets_the_light() -> None:
    lamp = FakeCamera(siren=False)
    alarm = Alarm({"street": lamp}, Meta())
    [outcome] = await alarm.switch_on("Ada", OWNER) or []
    assert outcome == Outcome("street", siren=None, light=True)
    assert not lamp.siren_on and lamp.light_on


async def test_the_state_survives_a_restart_and_the_cameras_are_told_again() -> None:
    meta = Meta()
    first = Alarm({"front_door": FakeCamera()}, meta, clock=lambda: 500.0)
    await first.switch_on("Ada", OWNER)
    door = FakeCamera()  # the service restarted: a new camera object, nothing told yet
    again = Alarm({"front_door": door}, meta, clock=lambda: 900.0)
    assert (await again.load()).on and again.state.by == "Ada"
    await again.keep_on()
    assert door.siren_on and door.light_on and again.state.kept_at == 900.0
    assert "light on {}" in door.told, "told again: the light settings to put back are kept"
    assert again.state.before["front_door"] == {"mode": 1, "state": 0, "bright": 60}
    assert AlarmState.from_json("not json") == AlarmState()


# --- the bot --------------------------------------------------------------------------------


def alarm_config(config: VidetteConfig) -> VidetteConfig:
    return config.model_copy(update={"alarm": config.alarm.model_copy(update={
        "cameras": ["front_door"]})})  # fmt: skip


async def alarm_bot(tmp_path: Path) -> tuple[Any, FakeCamera]:
    b = await bot(tmp_path, recipients="all")
    door = FakeCamera()
    db = b.db
    assert isinstance(db, Database)
    b.service.alarm = Alarm({"front_door": door}, db, clock=lambda: b.clock[0])
    b.service.config = alarm_config(b.service.config)
    return b, door


def tap(chat: int, message_id: int, data: str, name: str = "Ада") -> dict[str, Any]:
    return {
        "callback_query": {
            "id": f"cb-{data}", "data": data, "from": {"id": chat, "first_name": name},
            "message": {"message_id": message_id, "chat": {"id": chat},
                        "message_thread_id": ALERTS},
        }
    }  # fmt: skip


async def test_the_alarm_from_an_alert_asks_first_then_sounds_until_switched_off(
    tmp_path: Path,
) -> None:
    b, door = await alarm_bot(tmp_path)
    event_id = await event(b, "20260115-101500")
    rows = await alert(b, event_id)
    row = next(r for r in rows if r.chat_id == OWNER)
    keyboard = b.fake.last("sendMessage").params["reply_markup"]["inline_keyboard"]
    assert keyboard[-1] == [{"text": "🚨 Включить тревогу", "callback_data": "al:ask"}]
    assert row.message_id is not None

    await b.service.handle_update(tap(OWNER, row.message_id, "al:ask"))
    confirm = b.fake.last("sendMessage").params
    assert "Включить сирену и свет на камерах Дверь?" in confirm["text"]
    assert not door.siren_on, "nothing sounds before ✅"
    buttons = confirm["reply_markup"]["inline_keyboard"][0]
    assert [x["callback_data"] for x in buttons] == ["al:yes", "al:no"]

    confirm_id = b.fake.next_id
    await b.service.handle_update(tap(OWNER, confirm_id, "al:yes"))
    assert door.siren_on and door.light_on
    edited = b.fake.last("editMessageText").params
    assert "Тревога включена</b>: Ада" in edited["text"]
    assert edited["reply_markup"]["inline_keyboard"] == [
        [{"text": "⏹ Выключить тревогу", "callback_data": "al:off"}]
    ]
    pinned = {(c.params["chat_id"], c.params["message_id"])
              for c in b.fake.all("pinChatMessage")}  # fmt: skip
    assert (OWNER, confirm_id) in pinned and any(chat == MEMBER for chat, _m in pinned)
    told = [c.params for c in b.fake.all("sendMessage") if c.params["chat_id"] == MEMBER]
    assert "Тревога включена" in told[-1]["text"], "the other recipient gets it with ⏹"

    # five minutes later, a quiet reminder to both, still on
    b.clock[0] += 301
    await b.service.alarm_tick()
    reminders = [c.params for c in b.fake.all("sendMessage")
                 if "всё ещё включена" in c.params["text"]]  # fmt: skip
    assert {r["chat_id"] for r in reminders} == {OWNER, MEMBER}
    assert all(r["disable_notification"] for r in reminders) and door.siren_on

    await b.service.handle_update(tap(MEMBER, 1, "al:off", name="Боб"))
    assert not door.siren_on and not door.light_on
    offs = [c.params for c in b.fake.all("editMessageText")
            if "Тревога выключена</b>: Боб" in c.params["text"]]  # fmt: skip
    assert offs and all("reply_markup" not in o or o["reply_markup"] is None for o in offs)
    assert b.fake.all("unpinChatMessage")
    assert b.service.alarm is not None and not b.service.alarm.on


async def test_cancel_and_status_and_a_restart_with_the_alarm_on(tmp_path: Path) -> None:
    b, door = await alarm_bot(tmp_path)
    await b.service.handle_update(tap(OWNER, 5, "al:no"))
    assert b.fake.last("editMessageText").params["text"] == "Тревога не включена."
    assert not door.siren_on

    await b.service.handle_update(
        {"message": {"message_id": 6, "chat": {"id": OWNER}, "date": b.clock[0],
                     "text": "/status"}}
    )  # fmt: skip
    status = next(c.params for c in reversed(b.fake.all("sendMessage"))
                  if "Тревога выключена" in c.params["text"])  # fmt: skip
    assert "🔇 Тревога выключена" in status["text"]
    assert status["reply_markup"]["inline_keyboard"][-1][0]["callback_data"] == "al:ask"

    assert b.service.alarm is not None
    await b.service.alarm.switch_on("Ада", OWNER)
    door.siren_on = door.light_on = False  # the cameras were restarted meanwhile
    await b.service.alarm_resume()
    assert door.siren_on and door.light_on, "told again at start"
    restarted = b.fake.last("sendMessage").params
    assert "перезапускался" in restarted["text"]
    assert restarted["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "al:off"


@pytest.mark.parametrize("cameras", [["yard"]])
def test_an_alarm_camera_must_have_its_address_under_camera_ai(
    tmp_path: Path, cameras: list[str]
) -> None:
    with pytest.raises(ValueError, match=r"camera_ai\.cameras"):
        VidetteConfig.model_validate(
            {"storage": {"media_dir": str(tmp_path), "database": str(tmp_path / "v.db")},
             "alarm": {"cameras": cameras}}
        )  # fmt: skip
