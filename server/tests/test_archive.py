"""`vidette archive`: encrypted copies elsewhere, verified, kept for days; vacation mode.

Runs against a local folder target and a fake SSH host (a `ssh` on PATH that runs the
remote command with `sh` in a temporary "home"), with a fake `age` that passes bytes
through, so the whole pipeline runs anywhere; one test uses the real `age` when it is
installed.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from vidette.__main__ import main
from vidette.archive import manifest
from vidette.archive.engine import Archiver, datasets, read_state
from vidette.archive.pack import Member, find_tool, packed_stream, unpack
from vidette.archive.status import status_lines
from vidette.archive.target import (
    ArchiveError,
    LocalTarget,
    SshTarget,
    Throttle,
    check_rel,
    parse_target,
)
from vidette.archive.worker import due, window_start
from vidette.collect.clips import clip_id
from vidette.collect.prune import plan, stored_clips
from vidette.core.config import VidetteConfig
from vidette.db.schema import MIGRATIONS
from vidette.telegram import i18n
from vidette.vacation import read_vacation, set_vacation, vacation_path

RECIPIENT = "age1" + "q" * 58
DAY = 86400.0


@pytest.fixture(autouse=True)
def _private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDETTE_DATA", str(tmp_path / "data"))
    monkeypatch.delenv("VIDETTE_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # ssh control sockets, keys


@pytest.fixture
def fake_age(tmp_path: Path) -> str:
    """`age -r R` and `age -d -i K` both pass the bytes through: the pipeline, not the
    cipher, is what most tests look at."""
    path = tmp_path / "bin" / "age"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexec cat\n")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def fake_ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`ssh [options] host command`: runs the command with sh in a temporary home."""
    home = tmp_path / "remote-home"
    home.mkdir()
    path = tmp_path / "bin" / "ssh"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"#!{sys.executable}\n"
        "import os, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        "i = 0\n"
        "while args[i].startswith('-'):\n"
        "    i += 2 if args[i] in ('-o', '-p', '-i', '-l', '-F') else 1\n"
        "command = ' '.join(args[i + 1:])\n"
        f"os.chdir({str(home)!r})\n"
        "sys.exit(subprocess.call(['sh', '-c', command]))\n"
    )
    path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")
    return home


def add_clip(root: Path, at: float, *, size: int = 4000) -> str:
    cid = clip_id(at)
    clips = root / "clips"
    clips.mkdir(parents=True, exist_ok=True)
    (clips / f"{cid}.mp4").write_bytes(os.urandom(size))
    (clips / f"{cid}.json").write_text(json.dumps({"id": cid, "clip": f"clips/{cid}.mp4"}))
    frames = root / "frames" / cid
    frames.mkdir(parents=True)
    (frames / "1.jpg").write_bytes(b"jpeg" * 100)
    return cid


def make_config(tmp_path: Path, target: str, fake_age: str | None, **archive: Any) -> VidetteConfig:
    for name in ("street", "door"):
        (tmp_path / name).mkdir(exist_ok=True)
    section: dict[str, Any] = {
        "enabled": True,
        "target": target,
        "recipient": RECIPIENT,
        "age": fake_age or "age",
        "window": "00:00-00:00",  # the whole day
        "bandwidth": "100MB",
        "settle": "0s",
        "min_free": "1B",
    }
    if fake_age is None:
        section["encrypt"] = False
        section.pop("recipient")
    section.update(archive)
    return VidetteConfig.model_validate(
        {
            "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
            "clip_folders": [
                {"path": str(tmp_path / "street"), "camera": "street"},
                {"path": str(tmp_path / "door"), "camera": "front_door"},
            ],
            "people": {
                "dir": str(tmp_path / "people"),
                "identities": {"dir": str(tmp_path / "identities")},
            },
            "archive": section,
        }
    )


def serve_db(path: Path) -> None:
    connection = sqlite3.connect(path)
    for migration in MIGRATIONS:
        connection.executescript(migration)
    connection.commit()
    connection.close()


# --- config ------------------------------------------------------------------------------


def test_an_enabled_archive_needs_a_target_and_a_key() -> None:
    with pytest.raises(ValueError, match=r"needs archive\.target"):
        VidetteConfig.model_validate({"archive": {"enabled": True}})
    with pytest.raises(ValueError, match=r"archive\.recipient"):
        VidetteConfig.model_validate({"archive": {"enabled": True, "target": "/tmp/x"}})
    with pytest.raises(ValueError, match="age public key"):
        VidetteConfig.model_validate({"archive": {"recipient": "ssh-ed25519 AAAA"}})
    with pytest.raises(ValueError, match=r"archive\.window"):
        VidetteConfig.model_validate({"archive": {"window": "1-7"}})
    config = VidetteConfig.model_validate(
        {"archive": {"enabled": True, "target": "/tmp/x", "encrypt": False}}
    )
    assert config.archive.keep_days == 7 and config.archive.keep_local == "forever"


def test_targets_parse() -> None:
    ssh = parse_target("backup@nas:vidette-archive")
    assert isinstance(ssh, SshTarget) and ssh.root == "vidette-archive"
    assert ssh.host == "backup@nas" and ssh.port is None
    port = parse_target("ssh://backup@nas:2222/srv/archive")
    assert isinstance(port, SshTarget) and port.port == 2222 and port.root == "srv/archive"
    home = parse_target("host.example:~/a")
    assert isinstance(home, SshTarget) and home.root == "a"
    assert isinstance(parse_target("/mnt/usb/archive"), LocalTarget)
    assert isinstance(parse_target("~/archive"), LocalTarget)
    assert parse_target("a:/x").fingerprint != parse_target("b:/x").fingerprint
    with pytest.raises(ArchiveError):
        parse_target("ssh://host")


def test_archive_paths_are_plain() -> None:
    assert check_rel("street/2026-11-20/x.tar.age") == "street/2026-11-20/x.tar.age"
    for bad in ("../x", "a/../b", "a b", "a;rm", "/abs", "a//b"):
        with pytest.raises(ArchiveError):
            check_rel(bad)


def test_the_throttle_paces_and_drops_idle_credit() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    throttle = Throttle(1000.0, clock=lambda: now[0], sleep=sleep)
    throttle.spend(500)
    throttle.spend(500)
    assert sum(slept) == pytest.approx(1.0)
    now[0] += 60  # a long pause earns at most a second
    slept.clear()
    throttle.spend(3000)
    assert sum(slept) == pytest.approx(2.0)
    stop = threading.Event()
    stop.set()
    with pytest.raises(ArchiveError, match="stopped"):
        Throttle(None, stop=stop).spend(1)


# --- one object --------------------------------------------------------------------------


def test_a_packed_object_unpacks_to_the_same_files(tmp_path: Path, fake_age: str) -> None:
    root = tmp_path / "street"
    cid = add_clip(root, time.time() - 3600)
    members = [Member(root / "clips" / f"{cid}.mp4", f"clips/{cid}.mp4"),
               Member(root / "frames" / cid, f"frames/{cid}"),
               Member(root / "faces" / cid, f"faces/{cid}")]  # fmt: skip
    with packed_stream(members, age=fake_age, recipient=RECIPIENT) as (stream, packed):
        data = stream.read()
    assert set(packed.hashes) == {f"clips/{cid}.mp4", f"frames/{cid}/1.jpg"}
    out = tmp_path / "restored"
    source = tmp_path / "object"
    source.write_bytes(data)
    with source.open("rb") as handle:
        got = unpack(handle, out, age=fake_age, identity=tmp_path / "key")
    assert got.hashes == packed.hashes
    assert (out / "clips" / f"{cid}.mp4").read_bytes() == (
        root / "clips" / f"{cid}.mp4"
    ).read_bytes()


def test_unpack_keeps_members_inside_the_folder(tmp_path: Path) -> None:
    import io
    import tarfile

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        info = tarfile.TarInfo("../escape.txt")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"hi"))
    buffer.seek(0)
    source = tmp_path / "evil.tar"
    source.write_bytes(buffer.getvalue())
    with source.open("rb") as handle, pytest.raises(ArchiveError, match="outside"):
        unpack(handle, tmp_path / "out", age=None, identity=None)
    assert not (tmp_path / "escape.txt").exists()


def test_with_the_real_age_only_ciphertext_leaves(tmp_path: Path) -> None:
    try:
        age = find_tool("age")
        keygen = find_tool("age-keygen")
    except ArchiveError:
        pytest.skip("age is not installed")
    key = tmp_path / "key.txt"
    subprocess.run([keygen, "-o", str(key)], check=True, capture_output=True)
    public = subprocess.run([keygen, "-y", str(key)], check=True, capture_output=True,
                            text=True).stdout.strip()  # fmt: skip
    root = tmp_path / "street"
    cid = add_clip(root, time.time() - 3600)
    secret = (root / "clips" / f"{cid}.mp4").read_bytes()
    with packed_stream([Member(root / "clips", "clips")], age=age, recipient=public) as (
        stream,
        packed,
    ):
        data = stream.read()
    assert data.startswith(b"age-encryption.org/v1") and secret[:64] not in data
    source = tmp_path / "object"
    source.write_bytes(data)
    with source.open("rb") as handle:
        got = unpack(handle, tmp_path / "out", age=age, identity=key)
    assert got.hashes == packed.hashes
    other = tmp_path / "other.txt"
    subprocess.run([keygen, "-o", str(other)], check=True, capture_output=True)
    with source.open("rb") as handle, pytest.raises(ArchiveError, match="decrypt"):
        unpack(handle, tmp_path / "out2", age=age, identity=other)


# --- a run ---------------------------------------------------------------------------------


def test_a_run_copies_oldest_first_verifies_and_records(tmp_path: Path, fake_age: str) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), fake_age)
    now = time.time()
    old = add_clip(tmp_path / "street", now - 3 * 3600)
    new = add_clip(tmp_path / "door", now - 2 * 3600)
    (tmp_path / "street" / "clips" / "20260101-000000.json").write_text("{}")  # no video
    archiver = Archiver(config, clock=lambda: now)
    report = archiver.run()
    assert report.error is None and report.copied == 2 and report.failed == 0, report
    day = datetime.fromtimestamp(now - 3 * 3600).strftime("%Y-%m-%d")
    assert (tmp_path / "archive" / "street" / day / f"{old}.tar.age").is_file()
    copied = manifest.load(tmp_path / "door", target=archiver.target.fingerprint)
    assert set(copied) == {new} and copied[new].rel.startswith("front_door/")
    assert not list((tmp_path / "archive").rglob(".*.part"))
    # the next run has nothing new to send
    again = archiver.run()
    assert again.copied == 0 and again.target_days >= 1
    state = read_state(config)
    assert state["running"] is False and state["last"]["copied"] == 0
    # restore one clip, then a whole day
    count = archiver.restore(f"street/{day}", tmp_path / "back", identity=tmp_path / "k",
                             only=old)  # fmt: skip
    assert count == 1
    assert (tmp_path / "back" / "clips" / f"{old}.mp4").read_bytes() == (
        tmp_path / "street" / "clips" / f"{old}.mp4"
    ).read_bytes()


def test_the_target_keeps_its_days_and_its_size(tmp_path: Path, fake_age: str) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), fake_age, keep_days=2,
                         max_size="10kB")  # fmt: skip
    now = time.time()
    archive = tmp_path / "archive"
    today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    for days_ago in (0, 1, 5):
        day = datetime.fromtimestamp(now - days_ago * DAY).strftime("%Y-%m-%d")
        folder = archive / "street" / day
        folder.mkdir(parents=True)
        (folder / "x.tar.age").write_bytes(b"x" * 6000)
    (archive / "kept" / "old-camera").mkdir(parents=True)
    (archive / "kept" / "old-camera" / "part-0001.tar.age").write_bytes(b"k" * 50000)
    report = Archiver(config, clock=lambda: now).run()
    left = sorted(p.name for p in (archive / "street").iterdir())
    assert left == [today], report  # 5 days: too old; yesterday: over max_size
    assert (archive / "kept" / "old-camera" / "part-0001.tar.age").exists()
    assert report.kept_bytes >= 50000


def test_too_old_clips_are_not_sent_and_the_window_ends_a_run(
    tmp_path: Path, fake_age: str
) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), fake_age, keep_days=2)
    now = time.time()
    add_clip(tmp_path / "street", now - 5 * DAY)
    add_clip(tmp_path / "street", now - 3600)
    report = Archiver(config, clock=lambda: now).run()
    assert report.copied == 1 and report.too_old == 1
    shut = make_config(tmp_path, str(tmp_path / "archive2"), fake_age, keep_days=2,
                       window=_closed_window(now))  # fmt: skip
    report = Archiver(shut, clock=lambda: now).run()
    assert report.copied == 0 and report.left == 1 and "window" in (report.stopped or "")
    report = Archiver(shut, clock=lambda: now).run(ignore_window=True)
    assert report.copied == 1


def _closed_window(now: float) -> str:
    hour = (datetime.fromtimestamp(now).hour + 2) % 24
    return f"{hour:02d}:00-{(hour + 1) % 24:02d}:00"


def test_min_free_and_failures_stop_a_run(tmp_path: Path, fake_age: str) -> None:
    now = time.time()
    for n in range(4):
        add_clip(tmp_path / "street", now - 3600 - n * 60)
    full = make_config(tmp_path, str(tmp_path / "archive"), fake_age, min_free="1000TB")
    report = Archiver(full, clock=lambda: now).run()
    assert report.copied == 0 and "min_free" in (report.stopped or "") and report.left == 4

    class Broken(LocalTarget):
        def send(self, *args: Any, **kwargs: Any) -> Any:
            raise ArchiveError("connection refused")

    config = make_config(tmp_path, str(tmp_path / "archive"), fake_age)
    report = Archiver(config, clock=lambda: now,
                      target=Broken(tmp_path / "archive")).run()  # fmt: skip
    assert report.failed == 3 and "3 failures in a row" in (report.stopped or "")
    assert report.left == 1


def test_local_clips_go_only_when_copied_old_and_unneeded(tmp_path: Path, fake_age: str) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), fake_age, keep_local="1d")
    serve_db(tmp_path / "v.db")
    now = time.time()
    street = tmp_path / "street"
    gone = add_clip(street, now - 30 * 3600)
    labelled = add_clip(street, now - 29 * 3600)
    young = add_clip(street, now - 3600)
    (street / "labels.yaml").write_text(
        f"version: 1\nname: t\nentries:\n  - id: {labelled}\n    scenario: x\n"
        f"    status: draft\n    media: [clips/{labelled}.mp4]\n"
    )
    report = Archiver(config, clock=lambda: now).run()
    assert report.copied == 3 and report.local_deleted == 1, report
    left = {clip.id for clip in stored_clips(street)}
    assert left == {labelled, young} and gone not in left
    assert not (street / "frames" / gone).exists()


def test_without_the_serve_database_nothing_is_deleted_here(tmp_path: Path, fake_age: str) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), fake_age, keep_local="1d")
    now = time.time()
    add_clip(tmp_path / "street", now - 30 * 3600)
    report = Archiver(config, clock=lambda: now).run()
    assert report.copied == 1 and report.local_deleted == 0
    assert any("nothing deleted here" in note for note in report.notes)


def test_vacation_deletes_nothing_and_sends_everything(tmp_path: Path, fake_age: str) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), fake_age, keep_days=1,
                         keep_local="1d")  # fmt: skip
    serve_db(tmp_path / "v.db")
    now = time.time()
    old = add_clip(tmp_path / "street", now - 3 * DAY)
    stale = tmp_path / "archive" / "street" / "2001-01-01"
    stale.mkdir(parents=True)
    set_vacation(vacation_path(config.storage.database), True, by="test", now=now)
    report = Archiver(config, clock=lambda: now).run()
    assert report.vacation and report.copied == 1 and report.too_old == 0
    assert report.local_deleted == 0 and not report.removed_days and stale.exists()
    assert old in {clip.id for clip in stored_clips(tmp_path / "street")}
    set_vacation(vacation_path(config.storage.database), False, by="test")
    report = Archiver(config, clock=lambda: now).run()
    assert "street/2001-01-01" in report.removed_days and report.local_deleted == 1


def test_the_pruner_takes_copied_clips_first(tmp_path: Path) -> None:
    from vidette.collect.prune import Protection

    root = tmp_path / "street"
    now = time.time()
    first = add_clip(root, now - 5 * 3600)
    second = add_clip(root, now - 4 * 3600)
    manifest.add(root, manifest.Copied(second, "street/d/x", 1, "h", now, "t"))
    found = plan(root, Protection(), free_bytes=1, now=now, min_age_s=3600, span_s=120,
                 copied=manifest.copied_ids(root))  # fmt: skip
    assert [victim.clip.id for victim in found.victims] == [second]
    assert found.kept_oldest is not None and found.kept_oldest.id == first


def test_a_manifest_forgets_copies_whose_day_is_gone(tmp_path: Path) -> None:
    root = tmp_path / "street"
    for n, rel in enumerate(("street/2026-11-01/a.tar.age", "street/2026-11-20/b.tar.age")):
        manifest.add(root, manifest.Copied(f"c{n}", rel, 1, "h", 0.0, "t"))
    (manifest.manifest_path(root).parent / "garbage").write_text("x")
    with manifest.manifest_path(root).open("a") as handle:
        handle.write("not json\n")
    assert manifest.compact(root, lambda c: c.day == "2026-11-20") == 2
    assert set(manifest.load(root)) == {"c1"}


# --- over SSH ----------------------------------------------------------------------------


def test_over_ssh_with_standard_tools_only(tmp_path: Path, fake_age: str, fake_ssh: Path) -> None:
    config = make_config(tmp_path, "backup@nas:vidette-archive", fake_age,
                         keep_days=3)  # fmt: skip
    now = time.time()
    cid = add_clip(tmp_path / "street", now - 3600, size=300_000)
    old_day = datetime.fromtimestamp(now - 10 * DAY).strftime("%Y-%m-%d")
    (fake_ssh / "vidette-archive" / "street" / old_day).mkdir(parents=True)
    stale = fake_ssh / "vidette-archive" / "street" / old_day / ".x.part"
    stale.write_bytes(b"cut off")
    os.utime(stale, (now - 7200, now - 7200))
    archiver = Archiver(config, clock=lambda: now)
    assert isinstance(archiver.target, SshTarget)
    report = archiver.run()
    assert report.error is None and report.copied == 1, report
    assert report.removed_days == [f"street/{old_day}"]
    day = datetime.fromtimestamp(now - 3600).strftime("%Y-%m-%d")
    there = fake_ssh / "vidette-archive" / "street" / day / f"{cid}.tar.age"
    assert there.is_file() and not list(fake_ssh.rglob(".*.part"))
    assert report.target_free and report.target_free > 0
    assert archiver.target.names(f"street/{day}") == [f"{cid}.tar.age"]
    count = archiver.restore(f"street/{day}", tmp_path / "back", identity=tmp_path / "k")
    assert count == 1 and (tmp_path / "back" / "clips" / f"{cid}.mp4").is_file()


def test_a_copy_that_arrives_altered_is_not_a_copy(
    tmp_path: Path, fake_age: str, fake_ssh: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = SshTarget("host.example", "archive")
    import io

    import vidette.archive.target as module

    monkeypatch.setattr(
        module,
        "_REMOTE_SEND",
        module._REMOTE_SEND.replace(
            'cat > "$d/.$f.part"', 'cat > "$d/.$f.part"; echo tampered >> "$d/.$f.part"'
        ),
    )
    with pytest.raises(ArchiveError, match="did not arrive intact"):
        target.send("street/2026-11-20", "a.tar.age", io.BytesIO(b"payload"), None)
    assert not list((fake_ssh / "archive").rglob("a.tar.age"))
    assert not list((fake_ssh / "archive").rglob(".*.part"))


def test_put_reads_every_part_back_before_deleting(
    tmp_path: Path, fake_age: str, fake_ssh: Path
) -> None:
    config = make_config(tmp_path, "host.example:vidette-archive", fake_age)
    old = tmp_path / "old-camera"
    for n in range(5):
        (old / "clips").mkdir(parents=True, exist_ok=True)
        (old / "clips" / f"{n}.mp4").write_bytes(os.urandom(3000))
    archiver = Archiver(config)
    with pytest.raises(ArchiveError, match="private key"):
        archiver.put(old, "old-camera", part_size=7000, identity=None, delete=True)
    parts = archiver.put(old, "old-camera", part_size=7000, identity=tmp_path / "k",
                         delete=True, say=lambda _line: None)  # fmt: skip
    assert len(parts) == 3 and not old.exists()
    stored = sorted((fake_ssh / "vidette-archive" / "kept" / "old-camera").iterdir())
    assert [p.name for p in stored] == ["part-0001.tar.age", "part-0002.tar.age",
                                        "part-0003.tar.age"]  # fmt: skip
    assert [k.day for k in archiver.target.kept()] == ["old-camera"]
    log = json.loads((tmp_path / "archive-kept.json").read_text())
    assert log["old-camera"]["parts"][0]["files"] == 2
    archiver.restore("kept/old-camera", tmp_path / "back", identity=tmp_path / "k")
    assert len(list((tmp_path / "back" / "old-camera" / "clips").iterdir())) == 5


def test_a_part_that_comes_back_different_stops_the_delete(
    tmp_path: Path, fake_age: str, fake_ssh: Path
) -> None:
    config = make_config(tmp_path, "host.example:vidette-archive", fake_age)
    old = tmp_path / "old-camera"
    old.mkdir()
    (old / "a.mp4").write_bytes(os.urandom(3000))
    archiver = Archiver(config)

    class Corrupting(SshTarget):
        def open(self, rel: str) -> Any:
            import io

            stream, close = super().open(rel)
            data = bytearray(stream.read())
            data[-600] ^= 0xFF
            close()
            return io.BytesIO(bytes(data)), lambda: None

    archiver.target = Corrupting("host.example", "vidette-archive")
    with pytest.raises(ArchiveError, match="not what was sent"):
        archiver.put(old, "old", part_size=10**9, identity=tmp_path / "k", delete=True,
                     say=lambda _line: None)  # fmt: skip
    assert (old / "a.mp4").exists()


# --- vacation, schedule, status ------------------------------------------------------------


def test_vacation_file(tmp_path: Path) -> None:
    path = vacation_path(tmp_path / "v.db")
    assert read_vacation(path) is None
    first = set_vacation(path, True, by="cli", now=100.0)
    assert first is not None and first.since == 100.0
    again = set_vacation(path, True, by="telegram", now=200.0)
    assert again is not None and again.since == 100.0, "switching on twice keeps the start"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.write_text("{broken")
    broken = read_vacation(path)
    assert broken is not None, "a file that cannot be read keeps everything"
    assert set_vacation(path, False, by="cli") is None and read_vacation(path) is None


def test_the_worker_runs_once_a_night_and_hourly_on_vacation(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "a"), None, window="01:00-07:00")
    night = datetime(2026, 11, 21, 2, 30).timestamp()
    day = datetime(2026, 11, 21, 14, 0).timestamp()
    opened = window_start(config, night)
    assert opened == datetime(2026, 11, 21, 1, 0).timestamp()
    assert window_start(config, day) is None
    assert due(config, night, {}) and not due(config, day, {})
    assert not due(config, night, {"started": night - 600, "last": {"copied": 3}})
    failed = {"started": night - 1000, "last": {"error": "connection refused"}}
    assert due(config, night, failed) and not due(config, night - 500, failed)
    set_vacation(vacation_path(config.storage.database), True, by="test")
    assert due(config, day, {"started": day - 3700}) and not due(config, day, {"started": day})
    wrap = make_config(tmp_path, str(tmp_path / "a"), None, window="22:00-06:00")
    late = datetime(2026, 11, 21, 3, 0).timestamp()
    assert window_start(wrap, late) == datetime(2026, 11, 20, 22, 0).timestamp()


def test_status_lines(tmp_path: Path, fake_age: str) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), fake_age)
    now = time.time()
    i18n.use("ru")
    try:
        assert status_lines(config, now) == ["🗄 Архив: первая копия будет ночью, 00:00-00:00"]
        add_clip(tmp_path / "street", now - 3600)
        Archiver(config, clock=lambda: now).run()
        set_vacation(vacation_path(config.storage.database), True, by="test", now=now)
        lines = status_lines(config, now + 60)
        assert lines[0].startswith("🏖 Отпуск с ") and "/vacation off" in lines[0]
        assert lines[1].startswith("🗄 Архив: последняя копия ") and "1 ролик" in lines[1]
        assert lines[2].startswith("Там: ") and " дн., " in lines[2] and "свободно" in lines[2]
        i18n.use("en")
        assert status_lines(config, now + 60)[1].startswith("🗄 Archive: last copy")
    finally:
        i18n.use("en")


# --- the command line ------------------------------------------------------------------------


def test_cli_reads_only_what_it_needs(
    tmp_path: Path, fake_age: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("street", "door"):
        (tmp_path / name).mkdir()
    add_clip(tmp_path / "street", time.time() - 3600)
    path = tmp_path / "serve.yaml"
    path.write_text(
        f"storage: {{database: {tmp_path / 'v.db'}, media_dir: {tmp_path / 'media'}}}\n"
        f"clip_folders:\n  - {{path: {tmp_path / 'street'}, camera: street}}\n"
        'notifications:\n  telegram:\n    token: "${UNSET_TOKEN}"\n'
        f"archive:\n  enabled: true\n  target: {tmp_path / 'archive'}\n"
        f"  recipient: {RECIPIENT}\n  age: {fake_age}\n  window: '00:00-00:00'\n"
        "  settle: 0s\n  min_free: 1B\n"
    )
    assert main(["archive", "--config", str(path), "check"]) == 0
    out = capsys.readouterr().out
    assert "dataset   street" in out and "room " in out
    assert main(["archive", "--config", str(path), "sync", "--dry-run"]) == 0
    assert "dry run · copied 1 clip(s)" in capsys.readouterr().out
    assert not (tmp_path / "archive" / "street").exists()
    assert main(["archive", "--config", str(path), "sync"]) == 0
    assert "copied 1 clip(s)" in capsys.readouterr().out
    assert main(["archive", "--config", str(path), "list"]) == 0
    assert "street" in capsys.readouterr().out
    assert main(["archive", "--config", str(path), "vacation", "on"]) == 0
    assert "on vacation since" in capsys.readouterr().out
    assert main(["archive", "--config", str(path), "vacation", "off"]) == 0
    assert "not on vacation" in capsys.readouterr().out


def test_cli_keygen_never_overwrites(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    try:
        find_tool("age-keygen")
    except ArchiveError:
        pytest.skip("age is not installed")
    key = tmp_path / "keys" / "archive.key"
    assert main(["archive", "keygen", "--out", str(key)]) == 0
    out = capsys.readouterr().out
    assert "recipient: age1" in out and stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
    assert main(["archive", "keygen", "--out", str(key)]) == 2
    assert "exists" in capsys.readouterr().err


def test_datasets_default_to_the_clip_folders(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "a"), None)
    assert [(d.camera, d.path.name) for d in datasets(config)] == [
        ("street", "street"), ("front_door", "door")]  # fmt: skip
    shutil.rmtree(tmp_path / "door")
