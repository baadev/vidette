"""`vidette camera setup-reolink` against a stub camera: a dry run changes nothing, a real
run turns RTSP on, keeps the sharpest focus, writes private URL files and a disk-aware
collector command."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_camera_ai import SECRET, StubCamera

from vidette.cameraai.reolink import Credentials, ReolinkApi
from vidette.cameraai.setup import (
    GB,
    SetupOptions,
    parse_region,
    rtsp_url,
    setup_reolink,
    suggest_max_size_gb,
)

CHANGES = {"SetNetPort", "StartZoomFocus", "SetAutoFocus"}


class SetupCamera(StubCamera):
    """The stub camera plus ports, encoder and a focus motor."""

    def __init__(self) -> None:
        super().__init__()
        self.ports = {"rtspEnable": 0, "rtspPort": 554, "onvifEnable": 0, "httpsEnable": 1}
        self.focus = 40
        self.autofocus_off = False
        self.focus_moves: list[int] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        cmd = request.url.params["cmd"]
        body = json.loads(request.content)[0]
        extra: dict[str, Any] | None = None
        if cmd == "GetNetPort":
            extra = {"NetPort": dict(self.ports)}
        elif cmd == "SetNetPort":
            self.ports = dict(body["param"]["NetPort"])
            extra = {"rspCode": 200}
        elif cmd == "GetEnc":
            main = {"size": "3840*2160", "vType": "h265", "frameRate": 25}
            sub = {"size": "640*360", "vType": "h264", "frameRate": 10}
            extra = {"Enc": {"mainStream": main, "subStream": sub}}
        elif cmd == "GetZoomFocus":
            extra = {"ZoomFocus": {"channel": 0, "focus": {"pos": self.focus}, "zoom": {"pos": 0}}}
        elif cmd == "StartZoomFocus":
            move = body["param"]["ZoomFocus"]
            if move["op"] == "FocusPos":
                self.focus = move["pos"]
                self.focus_moves.append(move["pos"])
            extra = {"rspCode": 200}
        elif cmd == "SetAutoFocus":
            self.autofocus_off = bool(body["param"]["AutoFocus"]["disable"])
            extra = {"rspCode": 200}
        if extra is None:
            return super().handle(request)
        self.calls.append(cmd)
        if request.url.params.get("token") != f"tok{self.tokens}":
            return self._error(cmd, -6, "please login first")
        return self._ok(cmd, extra)


async def _no_sleep(_s: float) -> None:
    return None


def _options(tmp_path: Path, **extra: Any) -> SetupOptions:
    values: dict[str, Any] = {
        "name": "front_door", "host": "cam.test", "url_dir": tmp_path / "urls",
        "dataset_root": tmp_path / "data", "focus_region": (0.6, 0.0, 0.2, 0.5),
    }  # fmt: skip
    values.update(extra)
    return SetupOptions(**values)


async def _run(camera: SetupCamera, options: SetupOptions, free_gb: float = 100) -> Any:
    lines: list[str] = []
    grabbed: list[int] = []

    async def grab(url: str, out: Path) -> None:
        grabbed.append(camera.focus)
        out.write_bytes(b"jpeg")

    async def blur(image: Path, region: tuple[float, float, float, float]) -> float:
        return abs(camera.focus - 48) + 1.0  # sharpest at 48

    api: ReolinkApi = camera.api()
    report = await setup_reolink(
        api, Credentials("viewer", SECRET), options, say=lines.append, grab=grab, blur=blur,
        sleep=_no_sleep, free_bytes=lambda _p: int(free_gb * GB),
    )  # fmt: skip
    await api.aclose()
    return report, "\n".join(lines), grabbed


async def test_a_dry_run_changes_nothing_and_writes_nothing(tmp_path: Path) -> None:
    camera = SetupCamera()
    report, text, grabbed = await _run(camera, _options(tmp_path, dry_run=True))
    assert not CHANGES & set(camera.calls) and grabbed == []
    assert report.enabled == ["RTSP", "ONVIF"] and "would turn on: RTSP, ONVIF" in text
    assert "would try focus 24, 32, 40, 48, 56" in text
    assert not (tmp_path / "urls").exists()
    assert "--detect-url-file" in report.command and SECRET not in text


async def test_setup_turns_rtsp_on_keeps_the_sharpest_focus_and_writes_private_urls(
    tmp_path: Path,
) -> None:
    camera = SetupCamera()
    report, text, grabbed = await _run(camera, _options(tmp_path))
    assert camera.ports["rtspEnable"] == 1 and camera.ports["onvifEnable"] == 1
    assert grabbed == [24, 32, 40, 48, 56] and report.focus_set == 48
    assert camera.focus == 48 and camera.autofocus_off
    main, sub = report.files
    assert stat.S_IMODE(main.stat().st_mode) == 0o600 == stat.S_IMODE(sub.stat().st_mode)
    assert main.read_text().strip().endswith("@cam.test:554/h264Preview_01_main")
    assert sub.read_text().strip().endswith("/h264Preview_01_sub")
    assert SECRET not in text, "the password stays in the files"
    assert "streams: main 3840*2160 h265 25 fps, sub 640*360 h264 10 fps" in text
    assert "--max-size 15GB" in report.command and "--camera front_door" in report.command
    with pytest.raises(FileExistsError):
        await _run(SetupCamera(), _options(tmp_path, focus_region=None))
    again, _text, _g = await _run(SetupCamera(), _options(tmp_path, focus_region=None, force=True))
    assert again.focus_set is None and len(again.files) == 2


async def test_the_collector_command_fits_the_free_disk(tmp_path: Path) -> None:
    _report, text, _g = await _run(SetupCamera(), _options(tmp_path, dry_run=True), free_gb=17)
    assert "capped at 6 GB" in text
    assert suggest_max_size_gb(int(17 * GB)) == 6
    assert suggest_max_size_gb(int(5 * GB)) == 1
    assert suggest_max_size_gb(int(500 * GB)) == 15


def test_urls_escape_the_password_and_regions_are_checked() -> None:
    url = rtsp_url(Credentials("ad min", "p@ss/word"), "192.0.2.20", 554, "h264Preview_01_sub")
    assert url == "rtsp://ad%20min:p%40ss%2Fword@192.0.2.20:554/h264Preview_01_sub"
    assert parse_region("0.5,0,0.25,0.5") == (0.5, 0.0, 0.25, 0.5)
    for bad in ("0.9,0,0.2,0.5", "1,2", "0,0,0,0.5"):
        with pytest.raises(ValueError):
            parse_region(bad)
