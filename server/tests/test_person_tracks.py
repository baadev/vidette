"""One person, one identity per clip (ADR-0034): person tracks, faces on them, and what
the household is told.

The main fixture is synthetic, shaped like the clip ADR-0034 describes: two enrolled
people (Ada and Bob) in view for 85 s, one standing and one crouching; 20 faces of them,
37 to 64 px, mostly unreadable or at an angle; each recognised in one frame only. Before
tracks, the other faces became many strangers and the alert listed them. No picture of a
person anywhere: faces are boxes and the fake engine's vectors (`fakes/faces.py`).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fakes.faces import FakeFaceEngine, identity_vector, photo

from vidette.core.incidents import Incident
from vidette.people.check import PeopleCheck, build_report
from vidette.people.engine import DetectedFace
from vidette.people.identities import GroupFace, IdentityStore, SightingContext
from vidette.people.report import IdentityBrief, PeopleReport, people_line
from vidette.people.store import NewFace, PeopleStore
from vidette.people.tracks import link, track_of
from vidette.telegram.routing import known_only
from vidette.telegram.text import who_line
from vidette.triage.track import Sighting
from vidette.verdicts.base import Case

W, H = 1080, 1920  # a portrait frame, as the face check samples it
T0 = datetime(2026, 11, 14, 12, 0).timestamp()
ADA_BOX = (0.64, 0.20, 0.13, 0.21)  # standing
BOB_BOX = (0.43, 0.36, 0.17, 0.18)  # crouching
ADA_HEAD = (0.70, 0.222)
BOB_HEAD = (0.52, 0.392)


def sighting(t: float, box: tuple[float, float, float, float], score: float = 0.85) -> Sighting:
    return Sighting(t, score, box)


def face(
    centre: tuple[float, float],
    px: int,
    who: str,
    *,
    readable: bool = True,
    reason: str | None = None,
) -> DetectedFace:
    cx, cy = centre
    w = round(px * 0.8)
    return DetectedFace(
        box=(round(cx * W - w / 2), round(cy * H - px / 2), w, px),
        score=0.88 if readable else 0.75,
        face_px=px,
        readable=readable,
        unclear_reason=reason,
        embedding=identity_vector(*who.split("/")),
        crop=f"crop:{who}".encode(),
        frontal=0.42 if readable else 0.15,
        quality=8.5 if readable else 6.2,
        sharpness=15.0,
        frame=(W, H),
    )


def two_people_clip() -> tuple[list[list[DetectedFace]], list[float | None], list[Sighting]]:
    """The faces of the clip, frame by frame with their times, and the detector's boxes
    every second (with the gaps the real one had, and one person boxed twice)."""
    shots: list[tuple[float, list[DetectedFace]]] = [
        (0.0, [face(ADA_HEAD, 38, "blur-a0/0", readable=False, reason="too small"),
               face(BOB_HEAD, 52, "angle-b0/0")]),
        (4.0, [face(ADA_HEAD, 40, "angle-a4/0"),
               face(BOB_HEAD, 63, "blur-b4/0", readable=False, reason="uncertain")]),
        (12.0, [face(ADA_HEAD, 44, "blur-a12/0", readable=False, reason="turned away"),
                face(BOB_HEAD, 63, "blur-b12/0", readable=False, reason="uncertain")]),
        (16.1, [face(ADA_HEAD, 42, "angle-a16/0")]),
        (19.9, [face(ADA_HEAD, 41, "ada/seen")]),  # Ada recognised, once
        (24.0, [face(ADA_HEAD, 42, "angle-a24/0"),
                face(BOB_HEAD, 62, "blur-b24/0", readable=False, reason="uncertain")]),
        (28.1, [face(ADA_HEAD, 40, "angle-a28/0"),
                face(BOB_HEAD, 64, "blur-b28/0", readable=False, reason="uncertain")]),
        (39.9, [face(ADA_HEAD, 42, "blur-a40/0", readable=False, reason="uncertain"),
                face(BOB_HEAD, 56, "blur-b40/0", readable=False, reason="turned away")]),
        (47.9, [face(ADA_HEAD, 40, "blur-a48/0", readable=False, reason="low quality")]),
        (55.2, [face(BOB_HEAD, 53, "blur-b55/0", readable=False, reason="uncertain")]),
        (55.8, [face(BOB_HEAD, 52, "blur-b56/0", readable=False, reason="uncertain")]),
        (63.2, [face(BOB_HEAD, 53, "bob/seen")]),  # Bob recognised, once
        (63.8, [face(BOB_HEAD, 43, "angle-b64/0")]),
        (71.8, [face(BOB_HEAD, 45, "blur-b72/0", readable=False, reason="uncertain")]),
    ]  # fmt: skip
    boxes: list[Sighting] = []
    for second in range(86):
        if 52 <= second <= 60 or 77 <= second <= 81:
            continue  # the detector missed them (the real track has such gaps)
        if second <= 49:
            boxes.append(sighting(second, ADA_BOX, 0.86))
        boxes.append(sighting(second, BOB_BOX, 0.8))
        if second == 29:
            boxes.append(sighting(second, (0.43, 0.36, 0.29, 0.16), 0.3))  # Bob boxed twice
    return [faces for _t, faces in shots], [t for t, _faces in shots], boxes


@pytest.fixture
def household(tmp_path: Path) -> PeopleStore:
    store = PeopleStore(tmp_path / "people")
    for name in ("Ada", "Bob"):
        person = store.create(name)
        store.add_faces(
            person.id,
            [NewFace(identity_vector(name.lower(), str(i)), b"ref", 120, "t") for i in range(3)],
            kind="enrolled",
        )
    return store


def as_alert(report: PeopleReport) -> dict[str, Any]:
    return report.model_dump(mode="json")


# --- linking the detector's boxes ------------------------------------------------------------


def test_two_people_who_stay_apart_are_two_tracks_through_the_detectors_gaps() -> None:
    _faces, _times, boxes = two_people_clip()
    tracks = link(boxes)
    assert len(tracks) == 2, "the second box of Bob at 29 s is Bob, and the gaps are bridged"
    ada, bob = sorted(tracks, key=lambda t: t.points[0].box[1])
    assert ada.box_at(19.9) == pytest.approx(ADA_BOX)
    assert bob.box_at(55.5) == pytest.approx(BOB_BOX), "unseen 9 s, in the same place"
    assert bob.box_at(79.0) == pytest.approx(BOB_BOX)
    assert ada.box_at(70.0) is None, "Ada left: nothing is made up after her last box"


def test_a_person_who_moves_is_one_track_and_one_who_jumps_is_another() -> None:
    walking = [sighting(t, (0.1 + 0.03 * t, 0.3, 0.1, 0.25)) for t in range(10)]
    assert len(link(walking)) == 1
    apart = [sighting(0, (0.1, 0.3, 0.1, 0.25)), sighting(1, (0.8, 0.3, 0.1, 0.25))]
    assert len(link(apart)) == 2, "nobody crosses the frame in a second"
    gone = [sighting(0, (0.1, 0.3, 0.1, 0.25)), sighting(10, (0.3, 0.3, 0.1, 0.25))]
    assert len(link(gone)) == 2, "unseen 10 s and somewhere else: maybe someone else"


def test_a_person_missed_for_a_moment_next_to_someone_else_keeps_their_track() -> None:
    """Found on a real clip: Bob unseen for four seconds while Ada stands close by. Ada's
    box is Ada's; Bob's track waits for Bob instead of ending."""
    boxes = [sighting(t, ADA_BOX) for t in range(12)]
    boxes += [sighting(t, BOB_BOX) for t in range(12) if not 4 <= t <= 7]
    tracks = link(boxes)
    assert len(tracks) == 2 and sorted(len(t.points) for t in tracks) == [8, 12]


def test_two_people_crossing_end_their_tracks_rather_than_swap() -> None:
    """A walks right, B walks left, along one line; they meet in the middle. Whatever
    the tracks are, none holds boxes of both (scores tell A from B here)."""
    boxes = []
    for t in range(11):
        boxes.append(sighting(t, (0.1 + 0.06 * t, 0.3, 0.08, 0.2), 0.9))  # A
        boxes.append(sighting(t, (0.7 - 0.06 * t, 0.31, 0.08, 0.2), 0.6))  # B
    tracks = link(boxes)
    assert len(tracks) > 2, "they could not be told apart where they met"
    for track in tracks:
        assert len({p.score for p in track.points}) == 1, "a track holds one person only"


# --- which person a face is ----------------------------------------------------------------


def test_a_face_is_on_the_track_whose_box_holds_it_and_never_on_two() -> None:
    tracks = link(
        [sighting(t, ADA_BOX) for t in range(5)] + [sighting(t, BOB_BOX) for t in range(5)]
    )
    ada = next(t.id for t in tracks if t.points[0].box == ADA_BOX)
    bob = next(t.id for t in tracks if t.points[0].box == BOB_BOX)
    assert track_of(ADA_HEAD, 0.02, 2.5, tracks) == ada
    assert track_of(BOB_HEAD, 0.03, 0.0, tracks) == bob
    assert track_of((0.70, 0.40), 0.02, 2.0, tracks) is None, "at Ada's knees: not a face of hers"
    assert track_of(ADA_HEAD, 0.2, 2.0, tracks) is None, "bigger than a face of a person that size"
    assert track_of(ADA_HEAD, 0.02, 9.0, tracks) is None, "long after the last box"
    close = link([sighting(0, (0.40, 0.30, 0.10, 0.25)), sighting(0, (0.42, 0.31, 0.10, 0.25))])
    assert len(close) == 1 or track_of((0.46, 0.33), 0.02, 0.0, close) is None


# --- the face check, one person at a time ---------------------------------------------------


def test_the_clip_is_two_enrolled_people_and_no_stranger(
    household: PeopleStore, tmp_path: Path
) -> None:
    frames, times, boxes = two_people_clip()
    ids = IdentityStore(tmp_path / "identities", clock=lambda: T0 + 60)
    asked: list[bool] = []

    def assign(faces: list[GroupFace], known: float, weak: bool) -> IdentityBrief | None:
        asked.append(weak)
        context = SightingContext(T0, "street", "clip-folder", "c1", "/data/c1.mp4")
        return ids.assign(faces, context, known_score=known, weak=weak).brief

    report = build_report(
        frames, household.gallery(), engine="fake", threshold=0.4, times=times,
        identities=assign, tracks=link(boxes),
    )  # fmt: skip
    assert [(p.status, p.name) for p in report.seen] == [("known", "Ada"), ("known", "Bob")]
    ada, bob = report.seen
    assert ada.faces == 9 and ada.by_track == 8 and len(ada.tracks) == 1
    assert bob.faces == 11 and bob.by_track == 10 and len(bob.tracks) == 1
    assert report.tracks == 2 and asked == [] and ids.stats()["identities"] == 0
    alert = as_alert(report)
    assert known_only(alert, 2), "everyone the judge counted is ours"
    assert who_line(alert, 2, names=True) == "свои: Ada, Bob"
    assert who_line(alert, 2, names=False) == "свои"
    line = people_line(report, names=True)
    assert "faces matching nobody enrolled: 0" in line and "unknown face #" not in line
    assert "more faces followed to them through the clip" in line


def test_without_tracks_the_same_faces_are_many_people_but_never_numbered_strangers(
    household: PeopleStore, tmp_path: Path
) -> None:
    """The faces as they were grouped before ADR-0034 (no detector), with the identity
    rules of ADR-0034: still many people, which is why tracks matter; but no face here is
    big enough to start an identity, so none becomes «незнакомец №N»."""
    frames, times, _boxes = two_people_clip()
    ids = IdentityStore(tmp_path / "identities", clock=lambda: T0 + 60)
    context = SightingContext(T0, "street", "clip-folder", "c1", "/data/c1.mp4")
    report = build_report(
        frames, household.gallery(), engine="fake", threshold=0.4, times=times,
        identities=lambda faces, known, weak: ids.assign(
            faces, context, known_score=known, weak=weak
        ).brief,
    )  # fmt: skip
    others = [p for p in report.seen if p.status != "known"]
    assert len(others) >= 6 and report.tracks is None
    assert all(p.identity is None for p in others) and ids.stats()["identities"] == 0
    alert = as_alert(report)
    assert not known_only(alert, 2), "unreadable faces nobody followed stay unknown"
    line = who_line(alert, 2, names=True)
    assert line.startswith("свои: Ada, Bob и ") and line.count("незнаком") == 1
    assert len(line) < 60, "one short line, never a list"


def test_a_face_on_no_recognised_persons_track_stays_unknown(
    household: PeopleStore,
) -> None:
    """Not a weaker «an unreadable face is never assumed to be ours»: a third person whose
    face is never readable, next to a recognised one, is someone else."""
    third = (0.20, 0.50, 0.12, 0.2)
    boxes = [sighting(t, ADA_BOX) for t in range(10)] + [sighting(t, third) for t in range(10)]
    head = (0.26, 0.52)
    frames = [
        [face(ADA_HEAD, 70, "ada/seen"), face(head, 30, "blur-x1/0", readable=False)],
        [
            face(ADA_HEAD, 30, "blur-a2/0", readable=False),
            face(head, 30, "blur-x2/0", readable=False),
        ],
        [face(head, 31, "blur-x3/0", readable=False)],
    ]
    report = build_report(
        frames, household.gallery(), engine="fake", threshold=0.4, times=[1.0, 4.0, 8.0],
        tracks=link(boxes),
    )  # fmt: skip
    assert [(p.status, p.name) for p in report.seen] == [("known", "Ada"), ("unclear", None)]
    alert = as_alert(report)
    assert not known_only(alert, 2)
    assert who_line(alert, 2, names=True) == "свой: Ada и 1 незнакомец (лицо мелкое)"


def test_a_track_with_two_enrolled_people_on_it_lends_nobody_its_faces(
    household: PeopleStore,
) -> None:
    """The detector may have swapped two people on one track: then its unrecognised faces
    are nobody's by the track."""
    boxes = [sighting(t, ADA_BOX) for t in range(10)]
    frames = [
        [face(ADA_HEAD, 70, "ada/seen")],
        [face(ADA_HEAD, 70, "bob/seen")],
        [face(ADA_HEAD, 30, "blur-q1/0", readable=False)],
        [face(ADA_HEAD, 30, "blur-q2/0", readable=False)],
    ]
    report = build_report(
        frames, household.gallery(), engine="fake", threshold=0.4, times=[0.0, 3.0, 6.0, 6.5],
        tracks=link(boxes),
    )  # fmt: skip
    assert {p.name for p in report.known} == {"Ada", "Bob"}
    assert all(p.by_track == 0 for p in report.seen)
    assert [p.status for p in report.seen if p.status != "known"] == ["unclear"]


def test_a_face_borrowed_from_a_track_makes_nothing_else_ours(household: PeopleStore) -> None:
    """A readable face Ada has only by her track is no reference for likeness: a face off
    every track that looks like it is not Ada because of it."""
    boxes = [sighting(t, ADA_BOX) for t in range(4)]
    frames = [
        [face(ADA_HEAD, 70, "ada/seen")],
        [face(ADA_HEAD, 48, "angle-z1/0")],  # on Ada's track, not recognisable as her
        [face((0.1, 0.8), 48, "angle-z2/0")],  # off every track, like the face above
    ]
    report = build_report(
        frames, household.gallery(), engine="fake", threshold=0.4, times=[0.0, 2.0, 20.0],
        tracks=link(boxes),
    )  # fmt: skip
    assert [(p.status, p.faces) for p in report.seen] == [("known", 2), ("unknown", 1)]


async def test_the_check_asks_for_the_track_only_when_faces_need_linking(
    household: PeopleStore, tmp_path: Path
) -> None:
    clip = tmp_path / "f.jpg"
    clip.write_bytes(photo("face:ada/1"))
    case = Case(
        incident=Incident(source="clip-folder", source_id="s", camera="street", started_at=T0),
        media=(clip,),
    )
    asked: list[int] = []

    async def persons() -> list[Sighting]:
        asked.append(1)
        return []

    check = PeopleCheck(household, FakeFaceEngine())
    await check.check(case, persons=persons)
    assert asked == [], "one image, no times: nothing to link"

    async def broken() -> list[Sighting]:
        raise RuntimeError("detector gone")

    frames = [[face(ADA_HEAD, 70, "ada/seen")], [face(ADA_HEAD, 30, "blur-w/0", readable=False)]]
    assert await PeopleCheck._tracks(frames, [0.0, 1.0], broken) == []
    assert len(await PeopleCheck._tracks(frames, [0.0, 1.0], _boxes)) == 1


async def _boxes() -> list[Sighting]:
    return [sighting(t, ADA_BOX) for t in range(3)]


# --- tidying what the old rules made ---------------------------------------------------------


def test_tidy_lists_then_removes_after_a_backup_and_keeps_what_a_person_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio
    import time

    from vidette.__main__ import main
    from vidette.db import Database

    ids_dir = tmp_path / "identities"
    store = IdentityStore(ids_dir)
    now = time.time()

    def legacy(who: str, px: int, *, weak: bool) -> int:
        context = SightingContext(now, "street", "clip-folder", f"c-{who}", f"/data/{who}.mp4")
        with store._write() as conn:  # as live matching made them before ADR-0034
            identity = store._new_identity(conn)
            faces = [GroupFace(identity_vector(who, "0"), px, 0.9, b"crop")]
            store._add_sighting(conn, identity, faces, faces, context, weak=weak)
        return identity

    blurred, answered, big = (
        legacy("a", 30, weak=True),
        legacy("b", 40, weak=False),
        legacy("c", 90, weak=False),
    )
    brief = {"id": answered, "at": now, "first_seen": now}
    seen = {"n": 1, "status": "unknown", "score": 0.2, "confirmed": "stranger", "identity": brief}
    report = {"checked_at": "2026-11-20T22:52:00+02:00", "engine": "fake", "threshold": 0.4,
              "enrolled": 2, "seen": [seen]}  # fmt: skip

    async def answered_on_a_card() -> None:
        db = Database(tmp_path / "v.db")
        await db.connect()
        await db.insert_event("ev1", "street", now, "confirmed", [], [], {},
                              intent={"people": report})  # fmt: skip
        await db.close()

    asyncio.run(answered_on_a_card())
    config = tmp_path / "vidette.yaml"
    config.write_text(
        f"storage: {{database: {tmp_path / 'v.db'}, media_dir: {tmp_path / 'media'}}}\n"
        f"people:\n  enabled: true\n  track_unknown: true\n  dir: {tmp_path / 'people'}\n"
        f"  identities: {{dir: {ids_dir}}}\n"
    )
    monkeypatch.setenv("VIDETTE_CONFIG", str(config))
    assert main(["people", "identities", "tidy", "--camera", "street"]) == 0
    out = capsys.readouterr().out
    assert "would not have started 1 of them" in out and "kept: 1" in out and "dry run" in out
    assert store.stats()["identities"] == 3
    assert main(["people", "identities", "tidy", "--camera", "street", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "removed 1 identities" in out and "identities 3 → 2" in out
    assert store.get(blurred) is None and store.get(answered) and store.get(big)
    assert list((ids_dir / "backups").glob("identities-*.db"))
