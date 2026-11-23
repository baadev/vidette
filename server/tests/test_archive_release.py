"""ADR-0040: a verified copy in the archive lets a clip kept only near an alert (or for
its faces) go here once it is older than keep_local; such clips come back from the
archive when the bot is asked for them."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from test_archive import add_clip, make_config, serve_db
from test_telegram import OWNER, bot, event

from vidette.archive import manifest
from vidette.archive.engine import Archiver, datasets
from vidette.archive.restore import KEEP_S, RESTORED_DIR, Restorer
from vidette.archive.target import ArchiveError, LocalTarget
from vidette.collect.disk import DiskLimits, measure
from vidette.collect.prune import (
    ALERT,
    FACES,
    LABELLED,
    NEAR_ALERT,
    Protection,
    Pruner,
    PruneSettings,
    Release,
    plan,
    release_for,
    serve_stores,
    stored_clips,
)
from vidette.core.config import ArchiveConfig, VidetteConfig
from vidette.linked import find_linked
from vidette.vacation import set_vacation, vacation_path

H = 3600.0
DAY = 86400.0


@pytest.fixture(autouse=True)
def _private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDETTE_DATA", str(tmp_path / "data"))
    monkeypatch.delenv("VIDETTE_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def alert_at(database: Path, at: float, *, own: Path | None = None) -> None:
    """An alert at `at` on another camera: clips of every folder around it are near it."""
    connection = sqlite3.connect(database)
    clip = own or Path(f"/elsewhere/other/clips/{int(at)}.mp4")
    connection.execute(
        "INSERT INTO events (id, camera, started_at, ended_at, state, kinds, zones, geometry,"
        " source, source_ref, clip_path) VALUES (?, 'other', ?, ?, 'confirmed', '[]', '[]',"
        " '{}', 'clip-folder', ?, ?)",
        (f"ev-{at}", at, at + 20, str(clip), str(clip)),
    )
    connection.commit()
    connection.close()


# --- the rule ------------------------------------------------------------------------------


def test_a_copy_older_than_keep_local_lets_near_an_alert_and_faces_go(tmp_path: Path) -> None:
    root = tmp_path / "street"
    now = time.time()
    near, young_near, uncopied_near, alerted, labelled, faced = (
        add_clip(root, now - 30 * H), add_clip(root, now - 3 * H), add_clip(root, now - 29 * H),
        add_clip(root, now - 28 * H), add_clip(root, now - 27 * H), add_clip(root, now - 26 * H),
    )  # fmt: skip
    keep = Protection()
    for cid in (near, young_near, uncopied_near):
        keep.add(cid, NEAR_ALERT)
    keep.add(alerted, ALERT)
    keep.add(labelled, LABELLED)
    keep.add(faced, FACES)
    copied = frozenset({near, young_near, alerted, labelled, faced})
    release = Release(copied, DAY)
    found = plan(root, keep, free_bytes=float("inf"), now=now, min_age_s=H, span_s=120,
                 release=release)  # fmt: skip
    victims = {v.clip.id: v.whole for v in found.victims}
    assert victims == {near: True, faced: False}, "near an alert whole, faces only the video"
    assert found.protected[NEAR_ALERT] == 2 and found.protected[ALERT] == 1
    assert found.protected[LABELLED] == 1
    without = plan(root, keep, free_bytes=float("inf"), now=now, min_age_s=H, span_s=120)
    assert not without.victims, "without the archive nothing kept may go"


def test_serve_config_says_the_archive_and_vacation_keeps_everything(tmp_path: Path) -> None:
    database = tmp_path / "v.db"
    serve_db(database)
    config = tmp_path / "serve.yaml"
    base = f"storage:\n  database: {database}\n  media_dir: {tmp_path / 'media'}\n"
    config.write_text(base)
    assert serve_stores(config).archive_target is None
    archive = tmp_path / "archive"
    config.write_text(base + f"archive:\n  enabled: true\n  target: {archive}\n"
                      "  encrypt: false\n  keep_local: 1d\n")  # fmt: skip
    stores = serve_stores(config)
    assert stores.archive_target == LocalTarget(archive).fingerprint
    assert stores.keep_local_s == DAY
    root = tmp_path / "street"
    cid = add_clip(root, time.time() - 30 * H)
    manifest.add(root, manifest.Copied(cid, "street/d/x", 1, "h", 0.0, stores.archive_target))
    manifest.add(root, manifest.Copied("other", "street/d/y", 1, "h", 0.0, "another-target"))
    release = release_for(root, stores)
    assert release is not None and release.copied == {cid} and release.after_s == DAY
    set_vacation(vacation_path(database), True, by="test")
    assert release_for(root, stores) is None, "on vacation nothing more goes"
    for keep_local in ("forever", "${UNSET_KEEP}"):
        config.write_text(base + f"archive:\n  enabled: true\n  target: {archive}\n"
                          f"  keep_local: {keep_local}\n")  # fmt: skip
        assert serve_stores(config).keep_local_s is None


def test_the_collectors_pruner_takes_old_copies_near_an_alert(tmp_path: Path) -> None:
    database = tmp_path / "v.db"
    serve_db(database)
    archive = tmp_path / "archive"
    config = tmp_path / "serve.yaml"
    config.write_text(
        f"storage:\n  database: {database}\n  media_dir: {tmp_path / 'media'}\n"
        f"archive:\n  enabled: true\n  target: {archive}\n  encrypt: false\n  keep_local: 1d\n"
    )
    root = tmp_path / "street"
    now = time.time()
    old = add_clip(root, now - 30 * H, size=400_000)
    new = add_clip(root, now - 3 * H, size=400_000)
    for at in (now - 30 * H, now - 3 * H):
        alert_at(database, at + 10)
    fingerprint = LocalTarget(archive).fingerprint
    for cid in (old, new):
        manifest.add(root, manifest.Copied(cid, f"street/d/{cid}", 1, "h", now, fingerprint))
    prune = Pruner(root, PruneSettings(serve_config=config), clock=lambda: now)
    result = prune.run(measure(root, DiskLimits(max_dataset_bytes=500_000, min_free_bytes=0)))
    assert result.error is None and result.pruned == 1, result
    assert {c.id for c in stored_clips(root)} == {new}, "the young copy stays a day"
    assert "until the archive holds a copy" in prune.describe(500_000)


def test_keep_local_takes_old_copies_near_an_alert_and_face_videos(tmp_path: Path) -> None:
    config = make_config(tmp_path, str(tmp_path / "archive"), None, keep_local="1d")
    serve_db(tmp_path / "v.db")
    now = time.time()
    street = tmp_path / "street"
    near = add_clip(street, now - 30 * H)
    own = add_clip(street, now - 29 * H)
    young = add_clip(street, now - 3 * H)
    alert_at(tmp_path / "v.db", now - 30 * H + 10)
    alert_at(tmp_path / "v.db", now - 3 * H + 10)
    connection = sqlite3.connect(tmp_path / "v.db")  # an alert whose own clip is `own`
    clip = street / "clips" / f"{own}.mp4"
    connection.execute(
        "INSERT INTO events (id, camera, started_at, ended_at, state, kinds, zones, geometry,"
        " source, source_ref, clip_path) VALUES ('mine', 'street', ?, ?, 'confirmed', '[]',"
        " '[]', '{}', 'clip-folder', ?, ?)",
        (now - 29 * H, now - 29 * H + 20, str(clip), str(clip)),
    )
    connection.commit()
    connection.close()
    report = Archiver(config, clock=lambda: now).run()
    assert report.copied == 3 and report.local_deleted == 1 and report.released == 1, report
    left = {c.id for c in stored_clips(street)}
    assert near not in left and left == {own, young}, "the alert's own clip, the young copy"
    assert "kept near an alert or for faces until copied" in report.line()
    # on vacation nothing kept goes
    again = add_clip(street, now - 31 * H)
    alert_at(tmp_path / "v.db", now - 31 * H + 10)
    set_vacation(vacation_path(config.storage.database), True, by="test", now=now)
    report = Archiver(config, clock=lambda: now).run()
    assert report.released == 0 and again in {c.id for c in stored_clips(street)}


# --- restore ---------------------------------------------------------------------------------


def archived(tmp_path: Path, **archive: Any) -> tuple[VidetteConfig, Path, str]:
    """A street clip copied to a folder target, then gone here."""
    config = make_config(tmp_path, str(tmp_path / "archive"), None, **archive)
    now = time.time()
    street = tmp_path / "street"
    cid = add_clip(street, now - 5 * H, size=20_000)
    original = (street / "clips" / f"{cid}.mp4").read_bytes()
    assert Archiver(config, clock=lambda: now).run().copied == 1
    for path in (street / "clips").glob(f"{cid}.*"):
        path.unlink()
    import shutil

    shutil.rmtree(street / "frames" / cid)
    (tmp_path / "original.mp4").write_bytes(original)
    return config, street, cid


def test_a_clip_comes_back_from_the_archive_checked_and_kept_a_day(tmp_path: Path) -> None:
    config, street, cid = archived(tmp_path)
    clock = [time.time()]
    restorer = Restorer(config, clock=lambda: clock[0])
    assert restorer.cached("street", cid) is None
    path = restorer.fetch("street", cid)
    root = tmp_path / "media" / RESTORED_DIR / "street"
    assert path == root / "clips" / f"{cid}.mp4"
    assert path.read_bytes() == (tmp_path / "original.mp4").read_bytes()
    assert (root / "clips" / f"{cid}.json").is_file() and (root / "frames" / cid).is_dir()
    assert not (street / "clips" / f"{cid}.mp4").exists(), "never back into the clip folder"
    assert restorer.fetch("street", cid) == path, "the second ask is the copy here"
    folder = config.clip_folders[0]
    stamp = time.time() - 5 * H
    assert restorer.archived_between(folder, stamp - 30, stamp + 30) == [cid]
    assert restorer.archived_between(folder, stamp + 600, stamp + 700) == []
    clock[0] += KEEP_S + 60
    assert restorer.prune() >= 2 and restorer.cached("street", cid) is None
    with pytest.raises(ArchiveError, match="not in the archive"):
        restorer.fetch("street", "20200101-000000")


def test_a_damaged_or_unreachable_archive_is_an_error_not_a_clip(tmp_path: Path) -> None:
    config, street, cid = archived(tmp_path)
    [copy] = manifest.load(street).values()
    (tmp_path / "archive" / copy.rel).write_bytes(b"something else")
    with pytest.raises(ArchiveError):
        Restorer(config).fetch("street", cid)
    assert not list((tmp_path / "media" / RESTORED_DIR / "street").rglob("*.mp4"))

    class Offline(LocalTarget):
        def open(self, rel: str) -> Any:
            raise ArchiveError("ssh: connect to host work-pc port 22: Operation timed out")

    offline = Restorer(config, target=Offline(tmp_path / "archive"))
    with pytest.raises(ArchiveError, match="timed out"):
        offline.fetch("street", cid)


# --- the bot ---------------------------------------------------------------------------------


async def with_archive(tmp_path: Path, **archive: Any) -> Any:
    """The test bot with an archive on a folder target and the front door's clip there."""
    b = await bot(tmp_path)
    settings = ArchiveConfig(
        enabled=True, target=str(tmp_path / "archive"), encrypt=False, settle="0s",
        window="00:00-00:00", min_free="1B", **archive,
    )  # fmt: skip
    config = b.config.model_copy(update={"archive": settings})
    b.service.restorer = Restorer(config, clock=lambda: b.clock[0])
    return b, config


async def gone_alert(
    b: Any, config: VidetteConfig, clip_id: str, *, started: float | None = None
) -> Any:
    event_id = await event(b, clip_id, started=started)
    [ds] = datasets(config)
    [clip] = [c for c in stored_clips(ds.path) if c.id == clip_id]
    Archiver(config).copy_clip(ds, clip, None)
    for path in clip.files:
        path.unlink()
    row_id = await b.db.insert_telegram_message(
        OWNER, "alert", message_id=500, event_id=event_id, camera="front_door", data={}
    )
    return await b.db.get_telegram_message(row_id)


def sent_texts(b: Any) -> list[str]:
    return [str(c.params.get("text")) for c in b.fake.calls if c.method == "sendMessage"]


async def test_the_whole_clip_button_brings_a_clip_back_from_the_archive(tmp_path: Path) -> None:
    b, config = await with_archive(tmp_path)
    try:
        message = await gone_alert(b, config, "20261120-101500")
        await b.service.send_whole_clip(message)
        assert sent_texts(b) == ["📦 Достаю ролик из архива…"]
        videos = [f for c in b.fake.calls for f in c.files.values()]
        assert [name for name, _data in videos] == ["20261120-101500.mp4"]
        assert videos[0][1] == b"\x00\x00\x00\x18ftypmp42"
        b.fake.calls.clear()
        await b.service.send_whole_clip(message)  # within the day: no second fetch, no note
        assert sent_texts(b) == [] and len([c for c in b.fake.calls if c.files]) == 1
    finally:
        await b.service.api.aclose()
        await b.db.close()


async def test_an_unreachable_archive_is_said_plainly(tmp_path: Path) -> None:
    b, config = await with_archive(tmp_path)
    try:
        message = await gone_alert(b, config, "20261120-101500")

        class Offline(LocalTarget):
            def open(self, rel: str) -> Any:
                raise ArchiveError(f"{self.label}: ssh: connect to host: Operation timed out")

        offline = Offline(tmp_path / "archive")
        b.service.restorer = Restorer(config, target=offline)
        await b.service.send_whole_clip(message)
        texts = sent_texts(b)
        assert texts[0] == "📦 Достаю ролик из архива…"
        assert texts[1].startswith("🗄 Ролика здесь уже нет, а из архива его не достать (ssh:")
        assert offline.label not in texts[1], "the error without the archive's address"
        assert not [c for c in b.fake.calls if c.files]
        # a clip the archive never had: the old answer
        b.fake.calls.clear()
        other = await event(b, "20261120-111500")
        clip = tmp_path / "front-door" / "clips" / "20261120-111500.mp4"
        clip.unlink()
        row_id = await b.db.insert_telegram_message(
            OWNER, "alert", message_id=501, event_id=other, camera="front_door", data={}
        )
        row = await b.db.get_telegram_message(row_id)
        assert row is not None
        await b.service.send_whole_clip(row)
        assert len(sent_texts(b)) == 1 and "📦" not in sent_texts(b)[0]
    finally:
        await b.service.api.aclose()
        await b.db.close()


async def test_other_cameras_and_questions_find_clips_in_the_archive(tmp_path: Path) -> None:
    b, config = await with_archive(tmp_path)
    try:
        moment = datetime(2026, 11, 14, 21, 3, 4).astimezone().timestamp()  # the sidecar's
        message = await gone_alert(b, config, "20261114-210304", started=moment)
        row = await b.db.get_event(message.event_id)
        assert row is not None
        source = b.service._archive_source(OWNER, None, 500)
        assert source is not None
        linked = await find_linked(row, b.config, b.db, archive=source)
        [clip] = linked.clips
        assert clip.own and clip.restored and RESTORED_DIR in clip.path.parts, clip
        assert clip.event_id == row.id, "the clip still finds its event"
        assert sent_texts(b) == ["📦 Части роликов здесь уже нет, достаю их из архива…"]
        again = await find_linked(row, b.config, b.db, archive=source)
        assert len(again.clips) == 1 and len(sent_texts(b)) == 1, "said once"
        # the assistant asks with the chat of the question being answered
        assert b.service._archive_for_question() is None
        b.service._asking = (OWNER, None, 77)
        assert b.service._archive_for_question() is not None
    finally:
        await b.service.api.aclose()
        await b.db.close()


def test_restored_clips_never_enter_a_clip_folder(tmp_path: Path) -> None:
    config, street, cid = archived(tmp_path)
    Restorer(config).fetch("street", cid)
    from vidette.clipfolder import find_clips

    assert all(RESTORED_DIR not in p.parts for p in find_clips(street))
    assert json.loads((tmp_path / "media" / RESTORED_DIR / "street" / "clips"
                       / f"{cid}.json").read_text())["id"] == cid  # fmt: skip
