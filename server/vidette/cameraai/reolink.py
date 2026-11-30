"""A small client for a Reolink camera's HTTP API (`/api.cgi`), as far as Vidette needs it.

Login gives a token for about an hour; every call carries it, and a call refused for a
missing or stale token logs in again once. The camera's certificate is its own
self-signed one, so it is not verified by default (`verify=True` for a camera behind a
proper certificate). The password and the token are never put in an error message or a
log line.

The calls used: `GetAiState` (the onboard detector right now), `GetDevInfo`, for
`vidette camera setup-reolink`: `GetNetPort` / `SetNetPort`, `GetZoomFocus`,
`StartZoomFocus`, `SetAutoFocus`, and for the alarm (vidette.alarm, ADR-0047):
`GetAbility`, `GetWhiteLed` / `SetWhiteLed` (the spotlight) and `AudioAlarmPlay` (the
siren, in its manual mode: on until switched off).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from vidette.envfile import EnvFileError, parse_env_text

TOKEN_MARGIN_S = 60  # log in again this long before the lease runs out
STALE_TOKEN = (-6, -5)  # "please login first", "token expired" (rspCode)


class CameraApiError(Exception):
    """The camera refused or did not answer; the message is safe to log."""


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str

    def __repr__(self) -> str:  # never the password, not even in a traceback
        return f"Credentials(username={self.username!r}, password='***')"


def credentials_from_file(
    path: Path, *, username_key: str = "REOLINK_USER", password_key: str = "REOLINK_PASS"
) -> Credentials:
    """A KEY=VALUE file (chmod 600) with the camera's user name and password."""
    try:
        values = parse_env_text(path.expanduser().read_text(encoding="utf-8"), source=str(path))
    except (OSError, EnvFileError) as exc:
        raise CameraApiError(f"cannot read camera credentials from {path}: {exc}") from exc
    username = values.get(username_key)
    password = values.get(password_key)
    if not username or password is None:
        raise CameraApiError(f"{path} has no {username_key} and {password_key}")
    return Credentials(username, password.strip("'\""))


class ReolinkApi:
    def __init__(
        self,
        host: str,
        credentials: Credentials,
        *,
        port: int | None = None,
        https: bool = True,
        verify: bool = False,
        timeout_s: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Any = time.monotonic,
    ) -> None:
        scheme = "https" if https else "http"
        netloc = host if port is None else f"{host}:{port}"
        self._url = f"{scheme}://{netloc}/api.cgi"
        self._credentials = credentials
        self._client = httpx.AsyncClient(verify=verify, timeout=timeout_s, transport=transport)
        self._token: str | None = None
        self._token_until = 0.0
        self._clock = clock
        self.host = host

    async def aclose(self) -> None:
        if self._token is not None:
            with contextlib.suppress(CameraApiError):
                await self._post("Logout", [{"cmd": "Logout", "param": {}}], self._token)
            self._token = None
        await self._client.aclose()

    async def _post(self, cmd: str, body: list[dict[str, Any]], token: str | None) -> Any:
        params = {"cmd": cmd} if token is None else {"cmd": cmd, "token": token}
        try:
            response = await self._client.post(self._url, params=params, json=body)
        except httpx.HTTPError as exc:
            raise CameraApiError(f"{cmd}: cannot reach the camera at {self.host}: "
                                 f"{type(exc).__name__}") from exc  # fmt: skip
        if response.status_code != 200:
            raise CameraApiError(f"{cmd}: the camera answered HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise CameraApiError(f"{cmd}: the camera's answer is not JSON") from exc
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            raise CameraApiError(f"{cmd}: unexpected answer from the camera")
        return payload[0]

    async def login(self) -> None:
        user = {"Version": "0", "userName": self._credentials.username,
                "password": self._credentials.password}  # fmt: skip
        answer = await self._post("Login", [{"cmd": "Login", "param": {"User": user}}], None)
        token = (answer.get("value") or {}).get("Token") or {}
        if answer.get("code") != 0 or not token.get("name"):
            detail = (answer.get("error") or {}).get("detail") or "refused"
            raise CameraApiError(f"login to the camera at {self.host} failed: {detail}")
        self._token = str(token["name"])
        lease = float(token.get("leaseTime") or 3600)
        self._token_until = self._clock() + max(30.0, lease - TOKEN_MARGIN_S)

    async def call(
        self, cmd: str, param: Mapping[str, Any] | None = None, *, action: int | None = None
    ) -> dict[str, Any]:
        """One command; its `value`. Logs in when needed, and once more on a stale token."""
        body: dict[str, Any] = {"cmd": cmd, "param": dict(param or {})}
        if action is not None:
            body["action"] = action
        for attempt in (1, 2):
            if self._token is None or self._clock() >= self._token_until:
                await self.login()
            assert self._token is not None
            answer = await self._post(cmd, [body], self._token)
            if answer.get("code") == 0:
                value = answer.get("value")
                return value if isinstance(value, dict) else {}
            error = answer.get("error") or {}
            if error.get("rspCode") in STALE_TOKEN and attempt == 1:
                self._token = None
                continue
            raise CameraApiError(
                f"{cmd}: the camera said {error.get('detail') or 'error'} ({error.get('rspCode')})"
            )
        raise CameraApiError(f"{cmd}: no answer after logging in again")  # pragma: no cover

    async def ai_state(self, channel: int = 0) -> dict[str, Any]:
        """`{"people": {"alarm_state": 0|1, "support": 0|1}, "vehicle": …, "dog_cat": …}`."""
        return await self.call("GetAiState", {"channel": channel}, action=0)

    async def device_info(self) -> dict[str, Any]:
        info = (await self.call("GetDevInfo", {}, action=0)).get("DevInfo")
        return info if isinstance(info, dict) else {}


    # --- the alarm (ADR-0047) ----------------------------------------------------------------

    async def abilities(self, channel: int = 0) -> tuple[bool, bool]:
        """(siren, spotlight): whether this camera has them, from `GetAbility` (a read)."""
        value = await self.call(
            "GetAbility", {"User": {"userName": self._credentials.username}}, action=0
        )
        ability = value.get("Ability") if isinstance(value.get("Ability"), dict) else {}
        assert isinstance(ability, dict)
        channels = ability.get("abilityChn")
        own = channels[channel] if isinstance(channels, list) and len(channels) > channel else {}
        merged = {**ability, **(own if isinstance(own, dict) else {})}

        def permit(*names: str) -> bool:
            for name in names:
                entry = merged.get(name)
                if isinstance(entry, dict) and int(entry.get("permit") or 0) > 0:
                    return True
            return False

        return (
            permit("supportAudioAlarm", "alarmAudio"),
            permit("ledControl", "floodLight", "supportFLightCtrl"),
        )

    async def white_led(self, channel: int = 0) -> dict[str, Any]:
        """The spotlight's settings (`mode`, `state`, `bright`, …), a read."""
        led = (await self.call("GetWhiteLed", {"channel": channel}, action=0)).get("WhiteLed")
        return led if isinstance(led, dict) else {}

    async def set_white_led(
        self, *, state: int, channel: int = 0, mode: int | None = None, bright: int | None = None
    ) -> None:
        """The spotlight on (`state=1`) or off; `mode`/`bright` when given."""
        led: dict[str, Any] = {"channel": channel, "state": state}
        if mode is not None:
            led["mode"] = mode
        if bright is not None:
            led["bright"] = bright
        await self.call("SetWhiteLed", {"WhiteLed": led})

    async def siren(self, on: bool, channel: int = 0) -> None:
        """The siren in its manual mode: on until it is switched off (`on=False`)."""
        await self.call(
            "AudioAlarmPlay",
            # "manul" is how the camera spells it
            {"alarm_mode": "manul", "manual_switch": 1 if on else 0, "channel": channel},
            action=0,
        )
