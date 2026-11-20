"""Cameras added from the web app: address building, discovery and its never-touch
list, the stream test against a fake camera, the recorder supervisor, health, the API."""

from __future__ import annotations

import argparse
import asyncio
import json
import stat
import sys
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fakes.rtsp_camera import FakeRtspCamera, encode_test_stream
from fastapi.testclient import TestClient

from vidette.api.app import create_app
from vidette.cameras import discovery, probe
from vidette.cameras.health import CameraHealth, FolderFacts, folder_facts, folder_problems
from vidette.cameras.models import (
    ManagedCamera,
    candidate_paths,
    free_id,
    rtsp_url,
    slug,
    split_url,
    url_file,
)
from vidette.cameras.service import log_problem, recorder_command
from vidette.cameras.supervisor import FAILING_AFTER, CameraSupervisor, trim_log
from vidette.collect import cli as collect_cli
from vidette.core.config import VidetteConfig, validate_config_text
from vidette.runtime import AppRuntime

PASSWORD = "p@ss/word:1"


# --- models ---------------------------------------------------------------------------------


def test_slug_turns_a_typed_name_into_an_id() -> None:
    assert slug("Front door") == "front_door"
    assert slug("Двор") == "dvor"
    assert slug("  Ворота №2 ") == "vorota_2"
    assert slug("***") == "camera"
    assert free_id("Yard", {"yard", "yard_2"}) == "yard_3"


def test_rtsp_url_escapes_the_login_and_split_reads_it_back() -> None:
    url = rtsp_url("192.0.2.10", 554, "/stream1", "admin", PASSWORD)
    assert url == "rtsp://admin:p%40ss%2Fword%3A1@192.0.2.10:554/stream1"
    assert split_url(url) == ("192.0.2.10", 554, "/stream1")
    assert split_url("rtsp://192.0.2.10/cam/realmonitor?channel=1&subtype=0")[2] == (
        "/cam/realmonitor?channel=1&subtype=0"
    )
    with pytest.raises(ValueError):
        split_url("http://192.0.2.10/")


def test_candidate_paths_put_the_vendor_first_and_a_given_path_alone() -> None:
    assert candidate_paths("hikvision", None)[0] == "/Streams/Channels/101"
    assert candidate_paths(None, None)[0] == "/h264Preview_01_main"
    assert candidate_paths("reolink", "live0") == ["/live0"]


def test_camera_id_rules() -> None:
    with pytest.raises(ValueError):
        ManagedCamera(id="Front Door", name="x", host="192.0.2.10")
    with pytest.raises(ValueError):
        ManagedCamera(id="yard", name="x", host="192.0.2.10", rotate=45)


# --- discovery ------------------------------------------------------------------------------


async def test_discovery_never_touches_an_excluded_address() -> None:
    asked: list[tuple[str, int]] = []

    async def connector(host: str, port: int, timeout: float) -> bool:
        asked.append((host, port))
        return port == 554 and host == "192.0.2.20"

    async def onvif() -> dict[str, str | None]:
        return {"192.0.2.98": "PC pretending to be a camera", "192.0.2.21": "Camera 21"}

    async def arp() -> dict[str, str]:
        return {"192.0.2.98": "ec:71:db:00:00:01"}

    found = await discovery.discover(
        excluded=discovery.Excluded(["192.0.2.98", "192.0.2.128/25"]),
        hosts=["192.0.2.20", "192.0.2.98", "192.0.2.130", "192.0.2.21"],
        connector=connector,
        onvif=onvif,
        arp=arp,
    )
    assert {host for host, _ in asked} == {"192.0.2.20", "192.0.2.21"}
    assert [f.host for f in found] == ["192.0.2.20", "192.0.2.21"]
    assert found[0].rtsp and found[0].rtsp_port == 554
    assert found[1].onvif and found[1].name == "Camera 21" and not found[1].rtsp


async def test_discovery_keeps_a_service_port_only_for_a_known_camera_maker() -> None:
    async def connector(host: str, port: int, timeout: float) -> bool:
        return port == 9000  # RTSP is off on both

    async def arp() -> dict[str, str]:
        return {"192.0.2.30": "ec:71:db:aa:bb:cc", "192.0.2.31": "00:11:22:33:44:55"}

    found = await discovery.discover(
        excluded=discovery.Excluded(),
        hosts=["192.0.2.30", "192.0.2.31"],
        connector=connector,
        onvif=None,
        arp=arp,
        skip=["192.0.2.32"],
    )
    assert [(f.host, f.maker, f.rtsp) for f in found] == [("192.0.2.30", "Reolink", False)]


def test_excluded_reads_config_env_and_file(tmp_path: Path) -> None:
    file = tmp_path / "discovery-exclude"
    file.write_text("# my work computer\n192.0.2.7\n\nnot an address\n")
    excluded = discovery.Excluded.load(
        ["192.0.2.5"], env={discovery.ENV_EXCLUDE: "192.0.2.6, "}, file=file
    )
    assert all(host in excluded for host in ("192.0.2.5", "192.0.2.6", "192.0.2.7"))
    assert "192.0.2.8" not in excluded
    assert discovery.resolve_excluded("192.0.2.7", excluded)


async def test_no_multicast_question_when_a_never_touch_address_is_on_this_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(discovery, "local_address", lambda: "10.0.20.40")
    asked = False

    async def onvif() -> dict[str, str | None]:
        nonlocal asked
        asked = True
        return {}

    async def closed(host: str, port: int, timeout: float) -> bool:
        return False

    here = discovery.Excluded(["10.0.20.98"])
    await discovery.discover(excluded=here, hosts=[], connector=closed, onvif=onvif, arp=None)
    assert not asked
    elsewhere = discovery.Excluded(["192.0.2.98"])
    await discovery.discover(excluded=elsewhere, hosts=[], connector=closed, onvif=onvif, arp=None)
    assert asked


def test_only_private_networks_are_scanned() -> None:
    assert discovery.home_network("8.8.8.8") is None
    assert discovery.home_network("127.0.0.1") is None
    assert discovery.home_network(None) is None
    network = discovery.home_network("10.0.20.40")
    assert network is not None and network.num_addresses == 256


def test_probe_match_and_arp_parsing() -> None:
    answer = (
        "<d:ProbeMatch><d:Scopes>onvif://www.onvif.org/type/video "
        "onvif://www.onvif.org/name/Yard%20Cam onvif://www.onvif.org/hardware/X1</d:Scopes>"
        "<d:XAddrs>http://192.0.2.44:8000/onvif/device_service</d:XAddrs></d:ProbeMatch>"
    )
    assert discovery.parse_probe_match(answer) == (["192.0.2.44"], "Yard Cam")
    assert discovery.parse_probe_match("garbage") == ([], None)
    mac = "? (192.0.2.44) at ec:71:db:1:2:3 on en0 ifscope [ethernet]"
    linux = "192.0.2.45  0x1  0x2  3c:ef:8c:00:00:01  *  eth0"
    table = discovery.parse_arp(f"{mac}\n{linux}\n? (192.0.2.46) at (incomplete) on en0")
    assert table == {"192.0.2.44": "ec:71:db:01:02:03", "192.0.2.45": "3c:ef:8c:00:00:01"}
    assert discovery.maker_of(table["192.0.2.44"]) == ("reolink", "Reolink")


def test_config_refuses_a_bad_exclude_entry() -> None:
    report = validate_config_text("managed_cameras:\n  discovery:\n    exclude: [nonsense]\n")
    assert not report.valid
    assert validate_config_text(
        "managed_cameras:\n  max_size: 20GB\n  discovery:\n    exclude: [192.0.2.0/28]\n"
    ).valid


# --- the stream test ------------------------------------------------------------------------


@pytest.fixture(scope="module")
def stream(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return encode_test_stream(tmp_path_factory.mktemp("stream") / "test.h264")


async def test_stream_test_gives_facts_and_a_picture(stream: Path) -> None:
    camera = FakeRtspCamera(stream, credentials=("admin", PASSWORD))
    await camera.wake(30)
    try:
        url = rtsp_url("127.0.0.1", camera.port, "/live0", "admin", PASSWORD)
        result = await probe.test_stream(url)
        assert result.ok, result
        assert (result.width, result.height, result.codec) == (320, 240, "h264")
        assert result.snapshot is not None and result.snapshot[:2] == b"\xff\xd8"

        wrong = await probe.test_stream(
            rtsp_url("127.0.0.1", camera.port, "/live0", "admin", "nope")
        )
        assert not wrong.ok and wrong.code == probe.AUTH
        assert "nope" not in (wrong.detail or "")
    finally:
        await camera.sleep()


async def test_stream_test_says_why_not(stream: Path) -> None:
    camera = FakeRtspCamera(stream)
    port = await camera.reserve_port()  # asleep: the port is closed
    refused = await probe.test_stream(f"rtsp://127.0.0.1:{port}/live0")
    assert not refused.ok and refused.code == probe.REFUSED
    assert (await probe.test_stream("http://127.0.0.1/")).code == probe.BAD_ADDRESS
    assert probe.classify("method DESCRIBE failed: 404 Stream Not Found") == probe.NOT_FOUND
    assert probe.classify("Connection timed out") == probe.UNREACHABLE


# --- the recorder supervisor ----------------------------------------------------------------


async def test_supervisor_restarts_a_recorder_that_dies_and_stops_one_that_runs(
    tmp_path: Path,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    supervisor = CameraSupervisor(emit=emit, backoff_first_s=0.05)
    log = tmp_path / "logs" / "yard.log"
    dying = [sys.executable, "-c", "print('camera rejected the username or password (401)')"]
    supervisor.start("yard", dying, log)
    for _ in range(100):
        await asyncio.sleep(0.05)
        if supervisor.status("yard").failures >= FAILING_AFTER:
            break
    status = supervisor.status("yard")
    assert status.failing and status.restarts >= FAILING_AFTER and status.last_exit == 0
    assert "rejected the username" in (status.last_line or "")
    assert log_problem([status.last_line or ""]) == "recorder_auth"
    assert [p["failures"] for kind, p in events if kind == "camera.recorder_stopped"] == [
        1,
        FAILING_AFTER,
    ]
    await supervisor.stop("yard")

    supervisor.start("door", [sys.executable, "-c", "import time; time.sleep(60)"], log)
    for _ in range(100):
        await asyncio.sleep(0.02)
        if supervisor.status("door").running:
            break
    assert supervisor.status("door").running and supervisor.running() == ["door"]
    began = time.monotonic()
    await supervisor.stop_all()
    assert time.monotonic() - began < 5 and not supervisor.status("door").running


def test_log_is_cut_back_and_problems_are_read_from_it(tmp_path: Path) -> None:
    log = tmp_path / "x.log"
    log.write_bytes(b"line\n" * 1_000_000)
    trim_log(log)
    assert log.stat().st_size <= 1_000_000
    assert log_problem(["not recording: only 2 GB free; checking again every 1m"]) == (
        "recorder_disk"
    )
    assert log_problem(["camera rejected the username", "session 3: clip kept"]) is None
    assert log_problem([]) is None


def test_recorder_command_is_one_vidette_collect_understands(tmp_path: Path) -> None:
    config = VidetteConfig.model_validate({"managed_cameras": {"max_size": "2GB"}})
    serve = tmp_path / "vidette.yaml"
    serve.write_text("{}\n")
    camera = ManagedCamera(id="yard", name="Yard", host="192.0.2.10", rotate=270)
    command = recorder_command(camera, config, tmp_path / "cameras", serve)
    assert command[:4] == [sys.executable, "-m", "vidette", "collect"]
    parser = argparse.ArgumentParser()
    collect_cli.add_arguments(parser)
    args = parser.parse_args(command[4:])
    assert args.camera == "yard" and args.continuous and args.prune_oldest
    assert (args.rotate, args.max_size, args.early) == (270, "2GB", "8s")
    assert args.url_file == url_file(tmp_path / "cameras", "yard")
    wake = camera.model_copy(update={"mode": "wake"})
    assert "--continuous" not in recorder_command(wake, config, tmp_path / "cameras", None)
    assert "--prune-oldest" not in recorder_command(wake, config, tmp_path / "cameras", None)


# --- health ---------------------------------------------------------------------------------


def _clip(root: Path, name: str, *, fps: float = 15.0, stalled: bool = False) -> None:
    (root / ".vidette").mkdir(parents=True, exist_ok=True)
    (root / "clips").mkdir(exist_ok=True)
    (root / "frames" / name).mkdir(parents=True, exist_ok=True)
    (root / "clips" / f"{name}.mp4").write_bytes(b"0" * 1000)
    (root / "frames" / name / "1.jpg").write_bytes(b"\xff\xd8")
    stamp = datetime.strptime(name, "%Y%m%d-%H%M%S").astimezone()
    sidecar = {
        "id": name,
        "camera": "yard",
        "clip": f"clips/{name}.mp4",
        "frames": [f"frames/{name}/1.jpg"],
        "started_at": stamp.isoformat(),
        "ended_at": stamp.isoformat(),
        "duration_s": 10,
        "codec": "hevc",
        "width": 3840,
        "height": 2160,
        "fps": fps,
        "stop_reason": "motion_end",
        "health": {"frames": 100, "span_s": 10, "longest_stall_s": 4.0 if stalled else 0.0},
    }
    (root / "clips" / f"{name}.json").write_text(json.dumps(sidecar))


def test_folder_facts_and_problems(tmp_path: Path) -> None:
    root = tmp_path / "yard"
    now = datetime(2026, 5, 2, 12, 0, 0).astimezone().timestamp()
    for hour in range(6, 11):
        _clip(root, f"20260502-{hour:02d}0000", fps=6.0, stalled=hour >= 8)
    _clip(root, "20260430-100000")
    (root / "ring").mkdir()
    (root / "ring" / "seg.mkv").write_bytes(b"0" * 50_000)
    facts = folder_facts(root, now=now)
    assert facts.exists and facts.clips_total == 6 and facts.clips_24h == 5
    assert (facts.width, facts.height, facts.fps, facts.codec) == (3840, 2160, 6.0, "hevc")
    assert facts.frame is not None and facts.frame.name == "1.jpg"
    assert facts.disk_bytes < 50_000  # the ring is not the camera's footage
    assert facts.stalled_share == 0.5

    report = CameraHealth(id="yard", name="Yard", managed=False, source="folder", state="online")
    report.judge_latency_s, report.judged = 140.0, 10
    codes = [p.code for p in folder_problems(report, facts, now=now, judge_on=True)]
    assert codes == ["low_fps", "stalls", "judge_slow"]
    later = [p.code for p in folder_problems(report, facts, now=now + 3 * 86400, judge_on=False)]
    assert later[0] == "no_clips"
    missing = folder_problems(report, FolderFacts(), now=now, judge_on=True)
    assert [p.code for p in missing] == ["folder_missing"]


# --- the API --------------------------------------------------------------------------------


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppRuntime:
    monkeypatch.setenv("VIDETTE_WEB_DIST", str(tmp_path / "no-web-dist"))
    monkeypatch.setattr(discovery, "EXCLUDE_FILE", tmp_path / "no-exclude-file")
    config = VidetteConfig.model_validate(
        {
            "server": {"auth": {"mode": "none"}},
            "storage": {
                "media_dir": str(tmp_path / "media"),
                "database": str(tmp_path / "vidette.db"),
            },
            "managed_cameras": {
                "dir": str(tmp_path / "cameras"),
                "discovery": {"exclude": ["192.0.2.98"]},
            },
        }
    )
    return AppRuntime(config, config_warnings=["no incident source: configure frigate:"])


@pytest.fixture
def client(runtime: AppRuntime) -> Iterator[TestClient]:
    with TestClient(create_app(runtime, workers=False)) as test_client:
        yield test_client


def test_cameras_api_adds_changes_and_removes_a_camera(
    client: TestClient, runtime: AppRuntime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = client.get("/api/v1/cameras").json()
    assert empty["cameras"] == [] and empty["can_add"] and not empty["judge_on"]
    assert {"id": "reolink", "label": "Reolink"} in empty["vendors"]
    setup = client.get("/api/v1/setup").json()
    assert not setup["complete"]
    assert [s["id"] for s in setup["steps"] if not s["done"] and not s["optional"]] == [
        "camera",
        "judge",
        "rules",
        "alerts",
    ]

    tried: list[str] = []

    async def fake_test(url: str, *, rotation: int = 0) -> probe.StreamTest:
        tried.append(url)
        if "/Streams/Channels/101" not in url:
            return probe.StreamTest(ok=False, code=probe.NOT_FOUND)
        return probe.StreamTest(
            ok=True, codec="h264", width=1920, height=1080, fps=25.0, snapshot=b"\xff\xd8jpg"
        )

    monkeypatch.setattr(probe, "test_stream", fake_test)
    login = {"host": "192.0.2.10", "username": "admin", "password": PASSWORD}
    tested = client.post("/api/v1/cameras/test", json=login).json()
    assert tested["ok"] and tested["path"] == "/Streams/Channels/101"
    assert tested["snapshot"].startswith("data:image/jpeg;base64,")
    assert len(tried) == 2  # stopped at the first stream address that showed a picture

    created = client.post(
        "/api/v1/cameras", json={**login, "name": "Двор", "path": tested["path"], "rotate": 270}
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["id"], body["name"], body["managed"], body["host"]) == (
        "dvor",
        "Двор",
        True,
        "192.0.2.10",
    )
    assert PASSWORD not in created.text and "p%40ss" not in created.text

    secret = url_file(tmp_path / "cameras", "dvor")
    assert secret.read_text().strip().endswith("@192.0.2.10:554/Streams/Channels/101")
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    # the list keeps no login; the camera's folder is an incident source like any other
    listed = client.get("/api/v1/cameras")
    assert PASSWORD not in listed.text and "p%40ss" not in listed.text
    assert [f.camera for f in runtime.config.clip_folders] == ["dvor"]
    assert client.get("/api/v1/system").json()["clip_folders"][0]["camera"] == "dvor"
    done = {s["id"]: s["done"] for s in client.get("/api/v1/setup").json()["steps"]}
    assert done["camera"] is True

    again = client.post("/api/v1/cameras", json={**login, "name": "Again"})
    assert again.status_code == 409

    patched = client.patch("/api/v1/cameras/dvor", json={"name": "Yard", "enabled": False})
    assert patched.status_code == 200
    assert (patched.json()["name"], patched.json()["state"]) == ("Yard", "paused")
    assert client.patch("/api/v1/cameras/nope", json={"name": "x"}).status_code == 404
    assert client.get("/api/v1/cameras/dvor/snapshot").status_code == 404

    assert client.delete("/api/v1/cameras/dvor").status_code == 204
    assert not secret.exists() and runtime.config.clip_folders == []
    assert client.get("/api/v1/cameras").json()["cameras"] == []
    assert client.delete("/api/v1/cameras/dvor").status_code == 404


def test_cameras_api_refuses_the_never_touch_list_and_bad_input(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(url: str, *, rotation: int = 0) -> probe.StreamTest:
        raise AssertionError("an excluded address must not be connected to")

    monkeypatch.setattr(probe, "test_stream", never)
    for path, extra in (("/api/v1/cameras/test", {}), ("/api/v1/cameras", {"name": "PC"})):
        refused = client.post(path, json={"host": "192.0.2.98", **extra})
        assert refused.status_code == 409 and "never-touch" in refused.text
    pasted = client.post("/api/v1/cameras/test", json={"url": "rtsp://u:p@192.0.2.98/live"})
    assert pasted.status_code == 409
    assert client.post("/api/v1/cameras/test", json={}).status_code == 422
    assert client.post("/api/v1/cameras/test", json={"url": "http://x/"}).status_code == 422


def test_a_saved_camera_is_back_after_a_restart(tmp_path: Path, runtime: AppRuntime) -> None:
    with TestClient(create_app(runtime, workers=False)) as first:
        made = first.post("/api/v1/cameras", json={"host": "192.0.2.11", "name": "Gate"})
        assert made.status_code == 201
    again = AppRuntime(runtime.config.model_copy(update={"clip_folders": []}),
                       config_warnings=["no incident source: configure frigate:"])  # fmt: skip
    with TestClient(create_app(again, workers=False)) as second:
        cameras = second.get("/api/v1/cameras").json()["cameras"]
        assert [(c["id"], c["source"]) for c in cameras] == [("gate", "app")]
        system = second.get("/api/v1/system").json()
        assert system["config_warnings"] == []
        assert [f["camera"] for f in system["clip_folders"]] == ["gate"]

