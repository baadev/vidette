"""`vidette collect --ring-dir`: the ring on a disk of its own (a RAM disk, ADR-0035).

The ring lives in `<ring dir>/<camera>/ring/`, clips are cut next to it, a missing ring dir
is waited for, replaced by a ring in the dataset and taken back. A temporary folder stands
in for the RAM disk; `_same_disk` is told it is another disk.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sys
import time
from pathlib import Path

import pytest
from fakes.rtsp_camera import FakeRtspCamera, encode_street_stream
from test_collect_continuous import continuous_for, needs_ffmpeg, run_until, settings_for

from vidette.__main__ import main
from vidette.cameras.models import ManagedCamera
from vidette.cameras.service import recorder_command
from vidette.collect.clips import ClipMeta, adopt_leftovers
from vidette.collect.continuous import ContinuousCollector
from vidette.collect.disk import MB
from vidette.collect.ring import Segment
from vidette.collect.target import RtspTarget
from vidette.core.config import VidetteConfig


@pytest.fixture
def other_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every ring dir counts as a disk of its own (the tests have only one)."""
    monkeypatch.setattr(ContinuousCollector, "_same_disk", lambda self, path: False)


def collector_for(tmp_path: Path, *, free: int = 10**12, **cont: object) -> ContinuousCollector:
    target = RtspTarget.parse("rtsp://u:p@127.0.0.1:9/live", "t")
    values: dict[str, object] = {"ring_dir": tmp_path / "ram", "ring_wait_s": 0.3,
                                 "ring_check_s": 0.0}  # fmt: skip
    values.update(cont)
    return ContinuousCollector(target, settings_for(tmp_path / "street"),
                               continuous_for(**values), free=lambda _path: free)  # fmt: skip


async def test_a_missing_ring_dir_is_waited_for_then_replaced_then_taken_back(
    tmp_path: Path, other_disk: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    collector = collector_for(tmp_path)
    await collector.place_ring(asyncio.Event(), wait=True)
    assert collector._ring_path == tmp_path / "street" / "ring"
    assert not collector._separate and collector._scratch is None
    assert "not there (a RAM disk not mounted yet?)" in caplog.text
    assert "is missing or full: the ring is kept in" in caplog.text
    # the fallback ring recorded a segment meanwhile
    (tmp_path / "street" / "ring").mkdir(parents=True)
    old = tmp_path / "street" / "ring" / "20261121T010000+0200.mkv"
    old.write_bytes(b"x")
    assert not collector._ring_dir_back(time.monotonic())
    (tmp_path / "ram").mkdir()
    assert collector._ring_dir_back(time.monotonic()), "it is noticed while the stream runs"
    await collector.place_ring(asyncio.Event(), wait=False)
    assert collector._ring_path == tmp_path / "ram" / "street" / "ring"
    assert collector._separate and collector._scratch == tmp_path / "ram" / "street" / ".partial"
    assert collector._scratch.is_dir() and not old.exists(), "the fallback ring is cleared"
    assert "the ring is in" in caplog.text


async def test_a_dangling_link_left_by_a_hand_made_setup_is_removed(
    tmp_path: Path, other_disk: None
) -> None:
    dataset = tmp_path / "street"
    dataset.mkdir()
    (dataset / "ring").symlink_to(tmp_path / "gone" / "ring")
    (dataset / ".partial").symlink_to(tmp_path / "gone" / ".partial")
    collector = collector_for(tmp_path, ring_wait_s=0.0)
    await collector.place_ring(asyncio.Event(), wait=True)
    assert not (dataset / "ring").is_symlink() and not (dataset / ".partial").is_symlink()


async def test_a_full_ring_disk_counts_as_missing(tmp_path: Path, other_disk: None) -> None:
    (tmp_path / "ram").mkdir()
    collector = collector_for(tmp_path, free=1 * MB, ring_min_free_bytes=64 * MB,
                              ring_wait_s=0.0)  # fmt: skip
    await collector.place_ring(asyncio.Event(), wait=True)
    assert collector._ring_path == tmp_path / "street" / "ring"


def test_on_its_own_disk_the_ring_keeps_its_size_and_the_disk_its_floor(
    tmp_path: Path, other_disk: None
) -> None:
    ring = tmp_path / "ram" / "street" / "ring"
    ring.mkdir(parents=True)
    segments = []
    for n in range(8):
        path = ring / f"2026112{n}T000000+0200.mkv"
        path.write_bytes(b"s")
        segments.append(Segment(path, time.time() - 600 + 60 * n, 60.0, 100 * MB))
    collector = collector_for(tmp_path, ring_max_bytes=500 * MB, ring_min_age_s=3600.0)
    collector._use_ring(ring, scratch=ring.parent / ".partial", separate=True)
    collector._free = lambda _path: 10**12  # type: ignore[method-assign]
    collector._trim_separate(segments, 800 * MB)
    left = sorted(p.name for p in ring.iterdir())
    assert len(left) == 5, "the size cap holds; --ring-min-age does not apply here"
    # the disk is nearly full: the ring gives way to keep its floor free there...
    collector._free = lambda _path: 10 * MB  # type: ignore[method-assign]
    collector._trim_separate(segments[3:], 500 * MB)
    assert len(list(ring.iterdir())) == 4  # 500 + 10 - 64 MB: one segment goes
    # ...down to its last three segments at most
    collector._free = lambda _path: 0  # type: ignore[method-assign]
    collector._trim_separate(segments[4:], 400 * MB)
    collector._trim_separate(segments[4:], 400 * MB)
    assert len(list(ring.iterdir())) == 3


def test_clips_are_cut_next_to_the_ring_when_they_fit(tmp_path: Path, other_disk: None) -> None:
    collector = collector_for(tmp_path, ring_min_free_bytes=64 * MB)
    scratch = tmp_path / "ram" / "street" / ".partial"
    collector._use_ring(scratch.parent / "ring", scratch=scratch, separate=True)
    collector._free = lambda _path: 500 * MB  # type: ignore[method-assign]
    assert collector._cut_path(1000.0, 100 * MB).parent == scratch
    collector._free = lambda _path: 100 * MB  # type: ignore[method-assign]
    assert collector._cut_path(1000.0, 100 * MB).parent == tmp_path / "street" / ".partial"


async def test_a_cut_left_on_the_ring_disk_is_adopted(tmp_path: Path) -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    stream = encode_street_stream(tmp_path / "s.h264")
    scratch = tmp_path / "ram" / "street" / ".partial"
    scratch.mkdir(parents=True)
    import subprocess

    part = scratch / "1795000000000.mkv.part"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(stream), "-t", "4", "-c", "copy",
                    "-f", "matroska", str(part)], check=True)  # fmt: skip
    adopted = await adopt_leftovers(tmp_path / "street", camera="street", min_seconds=1.0,
                                    scratch=scratch)  # fmt: skip
    assert len(adopted) == 1 and not part.exists()
    assert (tmp_path / "street" / adopted[0].clip).is_file()


@pytest.fixture(scope="module")
def street(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    return encode_street_stream(tmp_path_factory.mktemp("street") / "street.h264")


@needs_ffmpeg
async def test_the_ring_and_the_cut_live_on_the_ring_disk(
    tmp_path: Path, street: Path, other_disk: None
) -> None:
    camera = FakeRtspCamera(street)
    await camera.reserve_port()
    await camera.wake(120)
    ram = tmp_path / "ram"
    ram.mkdir()
    dataset = tmp_path / "street"
    collector = ContinuousCollector(
        RtspTarget.parse(camera.url(), "t"),
        settings_for(dataset),
        continuous_for(ring_dir=ram, ring_max_bytes=50 * MB),
    )
    cuts: list[Path] = []
    real_cut_path = collector._cut_path

    def spy(start: float, need: int) -> Path:
        path = real_cut_path(start, need)
        cuts.append(path)
        return path

    collector._cut_path = spy  # type: ignore[method-assign]
    await run_until(collector, asyncio.Event(), lambda: collector.stats.clips >= 1, timeout=40)
    await camera.sleep()
    assert list((ram / "street" / "ring").glob("*.mkv")), "segments went to the ring disk"
    assert not (dataset / "ring").exists() or not list((dataset / "ring").glob("*.mkv"))
    assert cuts and all(path.parent == ram / "street" / ".partial" for path in cuts)
    assert not list((ram / "street" / ".partial").glob("*"))
    (sidecar,) = (dataset / "clips").glob("*.json")
    meta = ClipMeta.model_validate(json.loads(sidecar.read_text()))
    assert (dataset / meta.clip).is_file()


def test_cli_check_names_the_ring_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    monkeypatch.setenv("VIDETTE_RTSP_URL", "rtsp://u:p@127.0.0.1:9/live1")
    base = ["collect", str(tmp_path / "d"), "--continuous", "--check", "--min-free", "1B",
            "--ring-dir", str(tmp_path / "ram")]  # fmt: skip
    assert main(base) == 0
    assert "is missing (a RAM disk not mounted?)" in capsys.readouterr().out
    (tmp_path / "ram").mkdir()
    assert main([*base, "--ring-size", "300MB"]) == 0
    out = capsys.readouterr().out
    assert f"ring dir {tmp_path / 'ram'}:" in out and "ring     0 B of 300 MB" in out
    assert main([*base[:-1], str(Path(__file__).parent / "ram")]) == 2
    assert "inside the git work tree" in capsys.readouterr().err


def test_app_managed_cameras_pass_the_ring_dir(tmp_path: Path) -> None:
    config = VidetteConfig.model_validate(
        {"managed_cameras": {"ring_dir": str(tmp_path / "ram"), "ring_size": "300MB"}}
    )
    camera = ManagedCamera(id="yard", name="Yard", host="192.0.2.10")
    command = recorder_command(camera, config, tmp_path, None)
    assert command[command.index("--ring-dir") + 1] == str(tmp_path / "ram")
    assert command[0] == sys.executable
