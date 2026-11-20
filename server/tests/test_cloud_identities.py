"""Sharing the household's identities with the cloud judge, opt-in (ADR-0029).

Off by default: `tests/test_cloud_judge.py` pins that a cloud judge hears no name and sees
only the clip's frames. Here, with `understanding.vlm.cloud.share_identities: true`: the
enrolled people's names and a few of their enrolled reference crops go with the frames,
capped per person and in all, and nothing else from the people folder does (no confirmed
crop, no whole photo, no embedding, no folder without `person.json`, no name given to an
anonymous identity). Every image here is synthetic; no test talks to Anthropic.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from test_cloud_judge import (
    KEY,
    LEVEL_POLICY,
    PERSON,
    SAMPLE,
    StubAnthropic,
    claude_client,
    claude_endpoint,
    images,
    message,
    texts,
)

from vidette.core.config import VidetteConfig, VlmBackend, designed_feature_warnings
from vidette.eval.alerts import fingerprint
from vidette.eval.dataset import load_dataset
from vidette.people.references import (
    MAX_TOTAL,
    ReferenceFaces,
    pick_references,
    reference_captions,
    references_for,
    references_text,
)
from vidette.people.report import IdentityBrief, PeopleReport, SeenPerson
from vidette.people.store import NewFace, PeopleStore
from vidette.people.vectors import normalize
from vidette.verdicts.base import Case
from vidette.verdicts.frames import frame_set, to_jpegs
from vidette.verdicts.vlm import VlmJudge, scene_captions, vlm_judge
from vidette.vlm.budget import MemoryLedger
from vidette.vlm.claude import ClaudeClient

AT = datetime(2026, 11, 20, tzinfo=UTC)


def crop(tag: str) -> bytes:
    """A stand-in for an aligned JPEG crop: the JPEG start marker and a recognisable tag."""
    return b"\xff\xd8" + tag.encode() + b"\xff\xd9"


def axis(n: int) -> tuple[float, ...]:
    """An embedding unlike every other one (so the store files each face as asked)."""
    return normalize(1.0 if i == n else 0.0 for i in range(128))


def store_with(root: Path, people: dict[str, list[tuple[str, int, str]]]) -> PeopleStore:
    """`people`: display name → its faces as (tag, face_px, kind)."""
    store = PeopleStore(root)
    n = 0
    for name, faces in people.items():
        person = store.create(name)
        for kind in ("enrolled", "confirmed"):
            batch = []
            for tag, px, k in faces:
                if k != kind:
                    continue
                batch.append(NewFace(axis(n), crop(tag), px, f"photo:{tag}.jpg#0"))
                n += 1
            if batch:
                store.add_faces(person.id, batch, kind=kind, check_outliers=False)
    return store


def household(root: Path) -> PeopleStore:
    store = store_with(
        root,
        {
            "Alice": [("alice-small", 60, "enrolled"), ("alice-big", 200, "enrolled"),
                      ("alice-mid", 120, "enrolled"), ("alice-cam", 300, "confirmed")],
            "Bob": [("bob-1", 90, "enrolled")],
        },
    )  # fmt: skip
    # what must never go: a whole photo, and a folder nobody enrolled
    store.add_photo("alice", crop("alice-whole-photo"), ".jpg")
    (root / "dropped").mkdir(mode=0o700)
    (root / "dropped" / "x.jpg").write_bytes(crop("not-enrolled"))
    return store


def report(frames: int) -> PeopleReport:
    """Alice recognised; a stranger the household gave a name to and marked familiar."""
    familiar = IdentityBrief(id=7, name="Mr Neighbour", status="familiar", at=AT.timestamp(),
                             first_seen=AT.timestamp())  # fmt: skip
    return PeopleReport(
        checked_at=AT, engine="test", threshold=0.4, enrolled=2, frames_checked=frames,
        frames_with_readable_faces=1,
        seen=[
            SeenPerson(n=1, status="known", person="alice", name="Alice", score=0.62,
                       frames=[0], face_px=120),
            SeenPerson(n=2, status="unknown", score=0.1, closest="bob", identity=familiar),
        ],
    )  # fmt: skip


def door_case() -> Case:
    dataset = load_dataset(SAMPLE)
    entry = next(e for e in dataset.labels.entries if e.id == "door-handle-night")
    return dataclasses.replace(dataset.case(entry), people=report(3), triage=PERSON)


def _answer() -> dict[str, Any]:
    return {"scenario": "door_try", "description": "A person pulls the door.", "persons": 1,
            "first_person_frame": 1, "subject_frames": [4, 1], "confidence": 0.9}  # fmt: skip


def door_try(_params: dict[str, Any]) -> Any:
    return message(_answer())


def shared_config(people_dir: Path, **cloud: Any) -> VidetteConfig:
    values: dict[str, Any] = {"preset": "anthropic", "api_key": KEY, "share_identities": True}
    values.update(cloud)
    return VidetteConfig.model_validate(
        {"understanding": {"vlm": {"frames_per_call": 2, "cloud": values}},
         "people": {"enabled": True, "dir": str(people_dir)}}
    )  # fmt: skip


# --- what is picked ----------------------------------------------------------------------


def test_only_enrolled_crops_of_enrolled_people_the_sharpest_first(tmp_path: Path) -> None:
    store = household(tmp_path / "people")
    picked = pick_references(store, per_person=2)
    assert [(f.name, f.jpeg) for f in picked] == [
        ("Alice", crop("alice-big")), ("Alice", crop("alice-mid")), ("Bob", crop("bob-1")),
    ]  # fmt: skip
    sent = b"".join(f.jpeg for f in picked)
    for never in (b"alice-cam", b"alice-whole-photo", b"not-enrolled", b"alice-small"):
        assert never not in sent
    assert [f.jpeg for f in pick_references(store, per_person=1)] == [
        crop("alice-big"), crop("bob-1"),
    ]  # fmt: skip
    assert pick_references(store, per_person=0) == []
    assert len(pick_references(store, per_person=9)) == 3  # never more than 2 each


def test_the_total_cap_takes_one_of_everyone_before_anyone_s_second(tmp_path: Path) -> None:
    people = {f"P{i}": [(f"p{i}-a", 100, "enrolled"), (f"p{i}-b", 90, "enrolled")]
              for i in range(5)}  # fmt: skip
    store = store_with(tmp_path / "people", people)
    picked = pick_references(store, per_person=2)
    assert len(picked) == MAX_TOTAL == 6
    assert {f.name for f in picked} == set(people)  # everyone once, then one more for one
    assert len(pick_references(store, per_person=2, total=3)) == 3
    assert [f.name for f in picked] == sorted(f.name for f in picked)  # grouped by person


def test_an_unreadable_or_missing_folder_shares_no_face(tmp_path: Path) -> None:
    off = VidetteConfig.model_validate({"people": {"enabled": False}})
    assert references_for(off.people, 2).get() == []
    empty = ReferenceFaces(PeopleStore(tmp_path / "nobody"))
    assert empty.get() == []


def test_the_reference_photos_are_set_apart_from_the_scene(tmp_path: Path) -> None:
    # A judge counted the reference faces as people present ("Alice and two more people"
    # on a clip with Alice alone, 20.11): they are named as not part of the scene, and
    # the frame numbers and the people count are the scene's.
    store = household(tmp_path / "people")
    picked = pick_references(store, per_person=2)
    line = references_text(picked, 4)
    assert "3 face photo(s) of the household's own people (Alice, Bob)" in line
    assert "NOT part of the event: never count them as people present" in line
    assert "about these only (1 to 4)" in line
    assert reference_captions(picked) == [
        "REFERENCE PHOTOS of household members, NOT part of the scene.\nReference photo 1 "
        "of 3: Alice (not in the scene; never count as a person present)",
        "Reference photo 2 of 3: Alice (not in the scene; never count as a person present)",
        "Reference photo 3 of 3: Bob (not in the scene; never count as a person present)",
    ]
    assert scene_captions(2) == [
        "THE SCENE: the camera's 2 frame(s) of the event, in time order.\nScene frame 1 of 2",
        "Scene frame 2 of 2",
    ]


# --- what the cloud judge is sent ----------------------------------------------------------


async def test_opted_in_the_cloud_judge_gets_names_and_enrolled_crops_only(
    tmp_path: Path,
) -> None:
    household(tmp_path / "people")
    config = shared_config(tmp_path / "people")
    stub = StubAnthropic(door_try)
    client = claude_client(stub, claude_endpoint(api_key=KEY, share_identities=True))
    judge = vlm_judge(config, VlmBackend.cloud, client)
    assert judge.identities is not None
    case = door_case()
    verdict = await judge.judge(case, LEVEL_POLICY)
    told = texts(stub.requests[0])
    assert "recognized Alice (0.62)" in told
    assert "3 face photo(s) of the household's own people (Alice, Bob)" in told
    assert "persons (different people in the scene frames only, never the reference" in told
    assert "Mr Neighbour" not in told  # a name given to an anonymous identity never goes
    assert "familiar" in told  # the fact stays, without the name
    sent = images(stub.requests[0])
    chosen = await frame_set(case, 2, work_dir=tmp_path / "frames")
    clip = await to_jpegs(chosen.paths, max_side=client.endpoint.max_image_side)
    # the references first, apart from the scene; every picture has its label right
    # before it, so no photo of the household can pass for a person in the scene
    assert sent == [crop("alice-big"), crop("alice-mid"), crop("bob-1"), *clip]
    order = [
        b["text"] if b["type"] == "text" else "<image>"
        for b in stub.requests[0]["messages"][0]["content"]
    ]
    pictures = order[order.index("<image>") - 1 :]
    assert [p.split("\n")[-1] for p in pictures[::2]] == [
        "Reference photo 1 of 3: Alice (not in the scene; never count as a person present)",
        "Reference photo 2 of 3: Alice (not in the scene; never count as a person present)",
        "Reference photo 3 of 3: Bob (not in the scene; never count as a person present)",
        "Scene frame 1 of 2", "Scene frame 2 of 2",
    ]  # fmt: skip
    assert set(pictures[1::2]) == {"<image>"}
    assert pictures[0].startswith("REFERENCE PHOTOS of household members, NOT part of")
    assert pictures[6].startswith("THE SCENE: the camera's 2 frame(s)")
    assert verdict.images_sent == 5
    assert verdict.alert and verdict.label == "door_try"  # frame 1 shows it
    # the frame numbers of the answer are the clip's: a reference image is never a subject
    only_reference = StubAnthropic(
        lambda p: message({**_answer(), "subject_frames": [3]})
    )  # fmt: skip
    judge = vlm_judge(config, VlmBackend.cloud, claude_client(only_reference))
    assert (await judge.judge(case, LEVEL_POLICY)).abstained
    for record in (tmp_path / "people" / "alice").glob("faces.json"):
        embeddings = [line for line in record.read_text().splitlines() if "embedding" in line]
        assert embeddings and not any(e.split('"')[3] in told for e in embeddings)


async def test_off_by_default_and_never_for_a_local_model(tmp_path: Path) -> None:
    household(tmp_path / "people")
    off = shared_config(tmp_path / "people", share_identities=False)
    stub = StubAnthropic(door_try)
    client = claude_client(stub)
    assert vlm_judge(off, VlmBackend.cloud, client).identities is None
    await vlm_judge(off, VlmBackend.cloud, client).judge(door_case(), LEVEL_POLICY)
    told = texts(stub.requests[0])
    assert "Alice" not in told and "Bob" not in told and "reference" not in told
    assert len(images(stub.requests[0])) == 2
    # the opt-in is the cloud judge's: a local model is built and told as before
    on = shared_config(tmp_path / "people")
    local_stub = StubAnthropic(door_try)
    local = ClaudeClient(
        dataclasses.replace(client.endpoint, backend=VlmBackend.local), ledger=MemoryLedger(),
        sdk=local_stub.factory,
    )  # fmt: skip
    assert vlm_judge(on, VlmBackend.local, local).identities is None
    await VlmJudge(client=local, frames_per_call=2).judge(door_case(), LEVEL_POLICY)
    assert "Mr Neighbour" in texts(local_stub.requests[0])  # local hears every name
    assert len(images(local_stub.requests[0])) == 2


async def test_names_without_faces_when_reference_faces_is_zero(tmp_path: Path) -> None:
    household(tmp_path / "people")
    config = shared_config(tmp_path / "people", reference_faces=0)
    stub = StubAnthropic(door_try)
    judge = vlm_judge(config, VlmBackend.cloud, claude_client(stub))
    await judge.judge(door_case(), LEVEL_POLICY)
    told = texts(stub.requests[0])
    assert "recognized Alice" in told and "reference face" not in told
    assert len(images(stub.requests[0])) == 2


# --- validate and the eval ---------------------------------------------------------------


def test_validate_says_what_leaves_and_the_eval_tells_the_pipelines_apart(
    tmp_path: Path,
) -> None:
    on = shared_config(tmp_path / "people")
    said = " ".join(designed_feature_warnings(on))
    assert "share_identities" in said and "names of the people enrolled" in said
    assert "up to 2 reference face crop(s) of each (6 in all)" in said
    lonely = VidetteConfig.model_validate(
        {"understanding": {"vlm": {"cloud": {"preset": "anthropic", "share_identities": True}}}}
    )
    assert "nobody to share" in " ".join(designed_feature_warnings(lonely))
    off = shared_config(tmp_path / "people", share_identities=False)
    assert "share_identities" not in " ".join(designed_feature_warnings(off))
    assert fingerprint(on, judge="x") != fingerprint(off, judge="x")


def test_one_recognised_household_member_alone_wakes_nobody() -> None:
    # The policy the miscount broke (20.11): an `unless_known` level wakes nobody when the
    # face check recognised everyone the judge counted. The reference photos counted as
    # people ("persons": 3 for one person) made the same clip an alert.
    from vidette.core.config import Wake
    from vidette.telegram.routing import decide

    alice = {"seen": [{"n": 1, "status": "known", "person": "alice", "name": "Alice"}]}
    assert decide(Wake.unless_known, alice, 1, quiet=False) == "digest"
    assert decide(Wake.unless_known, alice, 3, quiet=False) == "alert"
    # a face too small to tell still wakes (ADR-0012: an uncertain match never silences)
    unclear = {"seen": [*alice["seen"], {"n": 2, "status": "unclear"}]}
    assert decide(Wake.unless_known, unclear, 1, quiet=False) == "alert"
    # and what the policy alerts on wakes whoever does it
    assert decide(Wake.always, alice, 1, quiet=False) == "alert"


async def test_the_scene_count_is_the_judges_count_with_references_shown(tmp_path: Path) -> None:
    # The judge's answer about people is read as the scene's: with three reference photos
    # sent, "persons": 1 stays 1 and a household member alone is not an alert.
    household(tmp_path / "people")
    config = shared_config(tmp_path / "people")
    answer = {"scenario": "door_try", "description": "Alice walks to the door.", "persons": 1,
              "first_person_frame": 1, "subject_frames": [1], "confidence": 0.9}  # fmt: skip
    stub = StubAnthropic(lambda _p: message(answer))
    judge = vlm_judge(config, VlmBackend.cloud, claude_client(stub))
    verdict = await judge.judge(door_case(), LEVEL_POLICY)
    assert verdict.persons == 1 and verdict.images_sent == 5
    assert not verdict.abstained  # frame 1 is the scene's first frame, not a reference photo
