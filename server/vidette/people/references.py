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


def references_text(first_number: int, faces: list[ReferenceFace]) -> str:
    """The line that tells the judge which images are references and whose they are,
    with the clip's frames keeping numbers 1 to `first_number - 1`."""
    by_name: dict[str, list[int]] = {}
    for number, face in enumerate(faces, start=first_number):
        by_name.setdefault(face.name, []).append(number)
    whose = "; ".join(
        f"{'images' if len(numbers) > 1 else 'image'} {', '.join(str(n) for n in numbers)}: {name}"
        for name, numbers in by_name.items()
    )
    last = first_number + len(faces) - 1
    return (
        f"After the clip's frames come {len(faces)} reference face photo(s) of people the "
        f"household enrolled as its own, not part of the event (images {first_number} to "
        f"{last}): {whose}. Use them only to tell whether someone in the clip is one of "
        "them; a face too small or turned away is not evidence either way. Frame numbers in "
        f"your answer count the clip's frames only (1 to {first_number - 1})."
    )
