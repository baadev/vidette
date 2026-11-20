"""Reference faces for a cloud judge, when the household opts in (ADR-0029).

By default a cloud judge never hears a name and never sees a reference photo (ADR-0026,
docs/cloud-judge.md). With `understanding.vlm.cloud.share_identities: true` it is told
the names of the people enrolled in `people.dir` and shown a few of their reference face
crops with every clip, so it can tell one of the household from a stranger when the
local face check could not read the face.

What is shared, and nothing else:

- only people enrolled in the people folder (a `person.json`), never an anonymous
  identity (ADR-0014), a familiar identity or a name someone gave one;
- only crops of kind `enrolled`: the aligned 112 x 112 face crops the store cut from
  the photos the household gave (`faces/<id>.jpg`), never a crop confirmed from footage,
  a whole photo (`photos/`), an embedding or anything else in the folder;
- at most `per_person` (1 or 2) crops of each, the sharpest first (the largest source
  face), and at most `MAX_TOTAL` in all, one of everyone before anyone's second.

The crops are read from the store as they are (no new file is written anywhere) and
kept in memory for `TTL_S`, so a newly enrolled person is shown within a minute.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from vidette.core.config import PeopleConfig
from vidette.people.store import PeopleStore, StoreError

logger = logging.getLogger(__name__)

MAX_PER_PERSON = 2
MAX_TOTAL = 6  # reference crops per call in all, whatever the household's size
MAX_CROP_BYTES = 64 * 1024  # an aligned crop is a few kB; anything larger is not one
TTL_S = 60.0


@dataclass(frozen=True)
class ReferenceFace:
    """One reference crop as the cloud judge is shown it."""

    name: str  # the display name the household enrolled the person under
    jpeg: bytes


def pick_references(
    store: PeopleStore, *, per_person: int, total: int = MAX_TOTAL
) -> list[ReferenceFace]:
    """The crops to show (see the module docstring): enrolled people only, enrolled crops
    only, the largest source faces first, one of everyone before anyone's second."""
    per_person = max(0, min(per_person, MAX_PER_PERSON))
    if per_person == 0 or total <= 0:
        return []
    chosen: list[list[ReferenceFace]] = []
    for person in store.people():
        faces = sorted(
            (f for f in store.faces(person.id) if f.kind == "enrolled"),
            key=lambda f: -f.face_px,
        )
        mine: list[ReferenceFace] = []
        for record in faces:
            if len(mine) >= per_person:
                break
            path = store.face_path(person.id, record.id)
            if path is None:
                continue
            data = path.read_bytes()
            if not data.startswith(b"\xff\xd8") or len(data) > MAX_CROP_BYTES:
                continue  # not an aligned JPEG crop: never sent
            mine.append(ReferenceFace(name=person.name, jpeg=data))
        if mine:
            chosen.append(mine)
    picked: list[ReferenceFace] = []
    for round_ in range(per_person):  # one of everyone first, then the seconds
        for mine in chosen:
            if round_ < len(mine) and len(picked) < total:
                picked.append(mine[round_])
    # the crops of one person next to each other, in the store's order
    order = {id(face): n for n, face in enumerate(f for mine in chosen for f in mine)}
    return sorted(picked, key=lambda face: order[id(face)])


class ReferenceFaces:
    """The household's opt-in to share with the cloud judge (ADR-0029): its enrolled
    names are told, and these reference crops shown, read from the people folder at most
    every `TTL_S`. No folder (known people off) or an unreadable one gives no crop
    (logged), never a failed verdict."""

    def __init__(
        self,
        store: PeopleStore | None,
        *,
        per_person: int = MAX_PER_PERSON,
        total: int = MAX_TOTAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._per_person = per_person
        self._total = total
        self._clock = clock
        self._cached: tuple[float, list[ReferenceFace]] | None = None

    def get(self) -> list[ReferenceFace]:
        now = self._clock()
        if self._cached is not None and now - self._cached[0] < TTL_S:
            return self._cached[1]
        if self._store is None:
            return []
        try:
            found = pick_references(self._store, per_person=self._per_person, total=self._total)
        except (StoreError, OSError) as exc:
            logger.warning("reference faces for the cloud judge not read: %s", exc)
            found = []
        self._cached = (now, found)
        return found


def references_for(people: PeopleConfig, per_person: int) -> ReferenceFaces:
    """The opt-in for a cloud judge: the reference crops of `people.dir`, none when known
    people are off, `per_person` is 0 or the folder cannot be used (the judge is then
    told only the names the face check found in the clip)."""
    store: PeopleStore | None = None
    if people.enabled and per_person > 0:
        from vidette.people.setup import store_for

        try:
            store = store_for(people)
        except StoreError as exc:
            logger.warning("reference faces for the cloud judge: %s", exc)
    return ReferenceFaces(store, per_person=per_person)


def references_text(faces: list[ReferenceFace], frames: int, *, then: str = "") -> str:
    """What the judge is told about the reference photos. They come before the scene,
    each labelled with its name (`reference_captions`), and the scene's frames after
    them, each labelled too: a judge once counted the reference faces as people present
    ("Alice and two more people" on a clip with Alice alone), so the photos are set apart
    in the text and next to each picture. `then`: what comes between the faces and the
    scene (the household's vehicles' photos, ADR-0032)."""
    names = ", ".join(dict.fromkeys(face.name for face in faces))
    return (
        f"Reference photos: before the scene come {len(faces)} face photo(s) of the "
        f"household's own people ({names}), each labelled with its name. They are NOT from "
        "this camera and NOT part of the event: never count them as people present and "
        "never give them as frames. Use them only to tell whether a person in the scene is "
        "one of the household; a face too small or turned away is not evidence either way. "
        "A person you recognise is one of the household: their ordinary presence is not a "
        "stranger's (take the policy's scenario for the household's own people when it has "
        "one), while anything the policy alerts on still counts whoever does it. "
        + (f"{then} " if then else "")
        + scene_text(frames)
    )


def scene_text(frames: int) -> str:
    """The sentence after the reference photos' description: where the scene starts."""
    return (
        f'Then come the scene\'s {frames} frame(s), each labelled "Scene frame n": frame '
        f"numbers and the number of people in your answer are about these only (1 to {frames})."
    )


def reference_captions(faces: list[ReferenceFace], *, total: int | None = None) -> list[str]:
    """The line right before each reference photo; `total`: all the reference photos of
    the call, when the household's vehicles' photos follow these (ADR-0032)."""
    total = total or len(faces)
    head = "REFERENCE PHOTOS of household members, NOT part of the scene.\n"
    return [
        f"{head if n == 1 else ''}Reference photo {n} of {total}: {face.name} (not in the "
        "scene; never count as a person present)"
        for n, face in enumerate(faces, start=1)
    ]
