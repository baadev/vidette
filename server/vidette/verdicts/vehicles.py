"""The household's own vehicles (ADR-0032): what the judges are told, and the policy rule.

`understanding.household.vehicles` lists the vehicles the household owns, each with a
description in the judge's words, an optional plate, an optional reference photo and the
cameras where it usually stands. On a clip from one of those cameras:

- **both judges** are told the vehicles as one line of facts, numbered for that camera
  ("The household's own vehicles …: 1: white hatchback, roof rack; 2: …"), and asked, with the
  scenario, which of them a person touches, opens, leans into, looks inside, sits on or
  hits (`household_vehicle`, 0 for none). A plate is said to a local model always and to
  a cloud judge only with `understanding.vlm.cloud.share_identities`;
- **a cloud judge with `share_identities`** is also shown each vehicle's reference photo,
  shrunk to `REFERENCE_SIDE`, in the labelled reference block before the scene
  (ADR-0030): after the household's faces, each right after a line naming it. A local
  model never gets the photos: its shared slot has no room for them.

**The policy rule** (`household_vehicles: {stranger, household}` on a policy with levels)
reads the answer, never the model's guess about who someone is: when the judge named a
household vehicle, the person is "household" only when the local face check recognised
everyone the judge counted as someone enrolled; anyone else (an unreadable face, a
familiar neighbour, a second person nobody recognised) is a stranger, as an uncertain
match never silences an alert (ADR-0012). A stranger's verdict below the `stranger`
scenario's level is raised to that scenario (only when the judge pointed at a frame that
shows its subject: an alert without one is an assumption, ADR-0017); the household's
verdict that named `stranger` is lowered to `household`. An abstention and `other`
without a vehicle stay as they were; the scenario the judge named is kept in
`Verdict.named` when the rule replaced it.

Two exceptions (ADR-0038), measured on the household's ratings: a judge that counted
nobody (`persons: 0`: a cat on the bonnet, the car itself driving off) raises nothing
(`vehicle_rule: nobody`), and a scenario in the rule's `trust` (its own words say nobody
touched a car: walked past, drove past) stands within `trust_hours` (`vehicle_rule:
trusted`); outside those hours it is raised as before.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from vidette.core.config import HouseholdConfig, HouseholdVehicle, in_window
from vidette.ffmpeg import MediaToolError
from vidette.people.report import PeopleReport
from vidette.verdicts.base import PolicyText, Verdict
from vidette.verdicts.frames import to_jpegs

logger = logging.getLogger(__name__)

REFERENCE_SIDE = 384  # px, the longer side of a vehicle's reference photo as sent
MAX_REFERENCE_BYTES = 256 * 1024  # after shrinking; anything larger is not sent
TTL_S = 60.0  # a changed photo is picked up within a minute

# What the judge is asked to report, in the answer's instructions. Short on purpose: a
# local model's shared slot holds 2048 tokens with the answer, and a clip of the vehicles'
# camera already came to about 1900 with this and the facts line (measured 20.11).
ANSWER = (
    "household_vehicle (number of the household vehicle a person touches, opens, leans "
    "into, looks inside, sits on or hits, or another vehicle hits or passes within touching "
    "distance of; not just walking or driving by; else 0)"
)


@dataclass(frozen=True)
class VehicleReference:
    """One vehicle's reference photo as a cloud judge is shown it."""

    number: int  # as the judge is told it on this camera (1-based)
    description: str
    jpeg: bytes


def vehicles_text(vehicles: Sequence[HouseholdVehicle], *, plates: bool) -> str:
    """The facts line about the household's vehicles on this camera ("" for none)."""
    if not vehicles:
        return ""
    listed = []
    for number, vehicle in enumerate(vehicles, start=1):
        text = f"{number}: {vehicle.description}"
        if plates and vehicle.plate:
            text += f", plate {vehicle.plate}"
        listed.append(text)
    return (
        "The household's own vehicles (others are not theirs): " + "; ".join(listed) + "."
    )


def reference_text(references: Sequence[VehicleReference], *, after_faces: bool) -> str:
    """What the judge is told about the vehicles' reference photos (after the faces'
    paragraph, or on their own), up to the sentence about the scene."""
    numbers = ", ".join(str(ref.number) for ref in references)
    where = (
        "After the face photos come" if after_faces else "Reference photos: before the scene come"
    )
    return (
        f"{where} {len(references)} photo(s) of the household's own vehicles "
        f"({numbers}), taken earlier, each labelled with its number. They are NOT part of "
        "the event: never count anything in them as present and never give them as frames; "
        "use them only to tell whether a vehicle in the scene is one of the household's."
    )


def vehicle_captions(
    references: Sequence[VehicleReference], *, start: int, total: int
) -> list[str]:
    """The line right before each vehicle's photo; `start` is the photo's number among
    all the reference photos of the call (the faces come first)."""
    captions = []
    for n, ref in enumerate(references, start=start):
        head = (
            "REFERENCE PHOTOS of the household's own vehicles, NOT part of the scene.\n"
            if n == start
            else ""
        )
        captions.append(
            f"{head}Reference photo {n} of {total}: household vehicle {ref.number}, "
            f"{ref.description} (taken earlier, not in the scene)"
        )
    return captions


def vehicle_answer(value: object, vehicles: Sequence[HouseholdVehicle]) -> str | None:
    """The id of the vehicle the judge's `household_vehicle` number names; None for 0, a
    number past the list, or no answer."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    index = int(value) - 1
    return vehicles[index].id if 0 <= index < len(vehicles) else None


def household_only(report: PeopleReport | None, persons: int | None) -> bool:
    """Everyone the judge counted was recognised by the face check as someone enrolled,
    and no other face was seen: narrower than routing's `known_only`, which also counts
    a familiar neighbour. No face check, a face too small to tell or a judge that did not
    count people all mean "not the household"."""
    if report is None or persons is None or persons < 1:
        return False
    known = report.known
    others = [p for p in report.seen if p.status != "known"]
    return bool(known) and not others and persons <= len(known)


def _relabel(
    policy: PolicyText, verdict: Verdict, scenario: str, side: Literal["stranger", "household"]
) -> Verdict:
    level = policy.scenario_level(scenario)
    return verdict.model_copy(
        update={
            "label": scenario,
            "level": None if level is None else level.name,
            "alert": level is not None and level.alerts,
            "vehicle_rule": side,
            "named": verdict.label,
        }
    )


def trusted(policy: PolicyText, scenario: str | None, at: float | None) -> bool:
    """The judge named one of the rule's `trust` scenarios ("walked past") at an hour
    when its reading stands (ADR-0038). An unknown time is not trusted: the rule raises,
    as before."""
    if scenario is None or scenario not in policy.vehicle_trust:
        return False
    window = policy.vehicle_trust_hours
    if window is None:
        return True
    if at is None or at <= 0:
        return False
    moment = datetime.fromtimestamp(at)
    return in_window(window, moment.hour * 60 + moment.minute)


def apply_rule(
    policy: PolicyText,
    verdict: Verdict,
    report: PeopleReport | None,
    *,
    shown: bool,
    at: float | None = None,
) -> Verdict:
    """The policy's household_vehicles rule on a verdict that names a household vehicle
    (see the module docstring). `shown`: the judge pointed at a frame of its subject;
    `at`: when the clip started (epoch seconds), for the rule's trust hours."""
    rule = policy.vehicle_rule
    if rule is None or verdict.household_vehicle is None or verdict.abstained:
        return verdict
    stranger, household = rule
    if household_only(report, verdict.persons):
        if household is not None and verdict.label == stranger:
            return _relabel(policy, verdict, household, "household")
        return verdict.model_copy(update={"vehicle_rule": "household"})
    if verdict.persons == 0:  # no one to be a stranger: a cat, a car driving off (ADR-0038)
        return verdict.model_copy(update={"vehicle_rule": "nobody"})
    if trusted(policy, verdict.label, at):  # it said they walked past, by day (ADR-0038)
        return verdict.model_copy(update={"vehicle_rule": "trusted"})
    target = policy.scenario_level(stranger)
    if target is None:
        return verdict
    names = [level.name for level in policy.levels]
    current = policy.scenario_level(verdict.label)
    if current is not None and names.index(current.name) <= names.index(target.name):
        return verdict.model_copy(update={"vehicle_rule": "stranger"})  # already as high
    if target.alerts and not shown:
        return verdict  # an alert needs a frame that shows it (ADR-0017)
    return _relabel(policy, verdict, stranger, "stranger")


class HouseholdVehicles:
    """The household's vehicles for one judge: which stand in view of a camera, and
    their reference photos (read and shrunk at most every `TTL_S`). A photo that is
    missing or cannot be read is left out, logged once; it never fails a verdict."""

    def __init__(
        self, config: HouseholdConfig, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._config = config
        self._clock = clock
        self._photos: dict[Path, tuple[float, bytes | None]] = {}
        self._warned: set[Path] = set()

    def at(self, camera: str) -> list[HouseholdVehicle]:
        return self._config.vehicles_at(camera)

    async def references(self, vehicles: Sequence[HouseholdVehicle]) -> list[VehicleReference]:
        found: list[VehicleReference] = []
        for number, vehicle in enumerate(vehicles, start=1):
            if vehicle.reference is None:
                continue
            jpeg = await self._photo(vehicle.reference)
            if jpeg is not None:
                found.append(VehicleReference(number, vehicle.description, jpeg))
        return found

    async def _photo(self, path: Path) -> bytes | None:
        now = self._clock()
        cached = self._photos.get(path)
        if cached is not None and now - cached[0] < TTL_S:
            return cached[1]
        data: bytes | None = None
        try:
            if not path.is_file():
                raise FileNotFoundError(str(path))
            shrunk = await to_jpegs([path], max_side=REFERENCE_SIDE)
            data = shrunk[0] if shrunk else None
            if data is not None and (
                not data.startswith(b"\xff\xd8") or len(data) > MAX_REFERENCE_BYTES
            ):
                raise ValueError("not a JPEG photo of a sensible size")
        except (MediaToolError, OSError, ValueError) as exc:
            data = None
            if path not in self._warned:
                self._warned.add(path)
                logger.warning("household vehicle photo %s not sent: %s", path, exc)
        self._photos[path] = (now, data)
        return data
