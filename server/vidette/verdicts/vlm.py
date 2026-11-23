"""The VLM judge: frames + the person's policy in plain words → a structured verdict.

It sees what a person would see: a few frames of the incident, in time order, the
camera name and time of day, what the upstream NVR detected (if anything), and the
policy text. It never sees a dataset's ground truth (`alert_on`), and it is told the
same things live and in `vidette eval`, so offline numbers mean something at home.

The answer follows a JSON schema:

    {"decision": "alert" | "silent" | "unsure",
     "label": "courier_dropping_parcel",          short snake_case name of what happened
     "description": "A courier leaves a box …",   one sentence about what is visible
     "confidence": 0.82}

`unsure` is an abstention: the frames do not show enough. Abstentions, timeouts, bad
answers and an exhausted daily budget all count as "no alert" and never notify; the
verdict says which it was. Latency, tokens and estimated cost ride on every verdict.
"""

from __future__ import annotations

import itertools
import logging
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from vidette.core.config import OTHER_SCENARIO, HouseholdVehicle, VidetteConfig, VlmBackend
from vidette.ffmpeg import MediaToolError
from vidette.people.references import (
    ReferenceFace,
    ReferenceFaces,
    reference_captions,
    references_for,
    references_text,
    scene_text,
)
from vidette.people.report import PeopleReport, people_line
from vidette.verdicts.base import (
    Case,
    FrameSet,
    OwnerWants,
    PolicyText,
    PreferenceText,
    Verdict,
)
from vidette.verdicts.frames import frame_set, to_jpegs
from vidette.verdicts.vehicles import ANSWER as VEHICLE_ANSWER
from vidette.verdicts.vehicles import (
    HouseholdVehicles,
    VehicleReference,
    apply_rule,
    reference_text,
    vehicle_answer,
    vehicle_captions,
    vehicles_text,
)
from vidette.vlm.client import VisionClient, VlmError
from vidette.vlm.slotbudget import SlotBudget, jpeg_size

logger = logging.getLogger(__name__)

# Every token here is paid on every call, and a shared llama.cpp slot may hold only 2048
# with four frames taking about 900 of them: every rule is kept, each said once and short.
SYSTEM_PROMPT = (
    "You review frames from one event of a home security camera, in time order, for the "
    "person who lives there, under their alert policy. Decide if it deserves an alert. "
    "Judge only what the frames show; never assume intent. Night frames are often grey "
    "infrared. If they do not show enough, answer unsure; do not guess. "
    "A person whose position changes between frames is walking, not lingering; how long "
    "someone stayed shows only across frames with no stall between them (a stall freezes "
    "the picture). Ordinary use is not an attempt: getting into or out of a car or a door, "
    "loading a car, unlocking a door and walking in. An attempt needs something visibly "
    "wrong: a handle pulled that stays shut, several doors or cars tried in turn, force, "
    "tools, broken glass. Name an alerting scenario only when the frames show it, else the "
    "closest one that does not alert. A person's act (filming or photographing, looking "
    "into a car, a hand on a handle or door) needs two frames or more that show it: a phone "
    "carried, a raised arm, a helmet or a delivery box is not filming, and someone walking "
    "or riding past is passing by. Describe what moves in the frames, the biggest first "
    "(a vehicle squeezing past a parked car, then the people). Describe actions, not looks: "
    "a person, never a guessed gender, age or ethnicity."
)

VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["alert", "silent", "unsure"]},
        "label": {"type": "string"},
        "description": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": ["decision", "label", "description", "confidence"],
    "additionalProperties": False,
}


def describe_case(case: Case, frames: int, timing: FrameSet | None = None) -> str:
    """The facts line block every VLM prompt starts with (shared with the labeller)."""
    incident = case.incident
    lines = [f"Camera: {incident.camera}."]
    if incident.started_at > 0:
        at = datetime.fromtimestamp(incident.started_at)
        lines.append(f"Local time: {at:%A %H:%M}.")
    duration = incident.duration_s or (timing.duration_s if timing is not None else None)
    if duration:
        lines.append(f"Recording: about {duration:.0f} s (not how long anyone stayed).")
    detected = ", ".join(incident.objects)
    if detected:
        where = f" in zones {', '.join(incident.zones)}" if incident.zones else ""
        lines.append(f"The camera's detector reported: {detected}{where}.")
    if case.context:
        lines.append(case.context)
    lines.append(f"{frames} frame(s) follow.")
    text = " ".join(lines)
    told = timing_text(timing) if timing is not None else None
    return f"{text}\n{told}" if told else text


def _s(seconds: float) -> str:
    return f"{seconds:.1f} s"


def timing_text(frames: FrameSet) -> str | None:
    """When each frame was taken and where the video stalled, for the judge (short: a
    shared server's slot holds about 2000 tokens with four frames)."""
    timed = [t for _path, t in frames.timed()]
    if not timed or any(t is None for t in timed):
        return None
    times = [float(t) for t in timed if t is not None]
    text = "Frame times: " + ", ".join(f"{n}: {_s(t)}" for n, t in enumerate(times, start=1))
    if frames.method == "activity":
        text += " (where the picture changed)"
    lines = [text + "."]
    if frames.note:
        lines.append(frames.note)
    health = frames.health
    if health is not None:
        for n, (before, after) in enumerate(itertools.pairwise(times), start=1):
            for start, end in health.gaps_between(before, after):
                lines.append(
                    f"The video stalled between frames {n} and {n + 1} "
                    f"({start:.1f} to {end:.1f} s): how much time passed is unknown."
                )
        if health.interrupted:
            lines.append(
                f"The recording was interrupted: {health.stalls} stall(s), "
                f"up to {_s(health.longest_stall_s)}."
            )
    return " ".join(lines)


def case_facts(
    case: Case,
    frames: int,
    *,
    backend: VlmBackend,
    quiet: bool = False,
    timing: FrameSet | None = None,
    share_names: bool = False,
) -> str:
    """`describe_case` plus the local face check's line, if there is one. Names of the
    people recognized go only to a local model; a cloud model hears "a known person",
    unless the household shares its own names with it (`share_names`, ADR-0029): then
    the enrolled people's names, never a name given to an anonymous identity."""
    facts = describe_case(case, frames, timing)
    local = backend is VlmBackend.local
    hint = people_line(case.people, names=local or share_names, quiet=quiet, identity_names=local)
    return f"{facts}\n{hint}" if hint else facts


def levels_schema(policy: PolicyText, *, vehicles: bool = False) -> dict[str, Any]:
    """The answer's schema for a policy with levels; `vehicles`: the household's vehicles
    were listed, so the judge says which one a person is at (ADR-0032)."""
    scenarios = [sid for level in policy.levels for sid, _ in level.scenarios]
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "scenario": {"type": "string", "enum": [*scenarios, OTHER_SCENARIO, "unsure"]},
            "description": {"type": "string"},
            "persons": {"type": "integer"},
            "first_person_frame": {"type": "integer"},
            "subject_frames": {"type": "array", "items": {"type": "integer"}},
            "confidence": {"type": "number"},
        },
        "required": [
            "scenario", "description", "persons", "first_person_frame", "subject_frames",
            "confidence",
        ],
        "additionalProperties": False,
    }  # fmt: skip
    if vehicles:
        schema["properties"]["household_vehicle"] = {"type": "integer"}
        schema["required"].insert(-1, "household_vehicle")
    return schema


def levels_block(policy: PolicyText) -> str:
    """The scenarios a policy with levels asks the judge to choose from."""
    lines = ["Scenarios by level, highest first; if several fit, take the highest."]
    for level in policy.levels:
        kind = "an alert" if level.alerts else "not an alert"
        lines.append(f"Level {level.name} ({kind}):")
        lines += [f"- {sid}: {' '.join(text.split())}" for sid, text in level.scenarios]
    lines.append(f"- {OTHER_SCENARIO}: none of the scenarios above (not an alert).")
    return "\n".join(lines)


# The household's examples (ADR-0033): after the clip's facts, under their own heading, so
# that a judge never reads them as part of the policy. Kept short: every character is
# paid on every call, and a local model's slot is small.
PREFERENCES_HEAD = (
    "The owner's preferences learned from feedback (alerts they rated on this camera; "
    "examples, not rules: they never change the scenario):"
)
OWNER_WANTS = (
    'owner_wants ("no" only if this event is like a "not needed" example and unlike every '
    '"useful" one, else "yes"; "unsure" if you cannot tell)'
)
OWNER_WANTS_SCHEMA: dict[str, Any] = {"type": "string", "enum": ["yes", "no", "unsure"]}


def preferences_block(preferences: PreferenceText | None, budget: int) -> str | None:
    """The examples a judge hears, newest first, one useful and one not needed in turn
    until `budget` characters are used; None when there is nothing to say."""
    if not preferences or budget <= 0:
        return None
    useful: list[str] = []
    needless: list[str] = []
    used = 0
    turns = max(len(preferences.useful), len(preferences.not_needed))
    for index in range(turns):
        for kind, source in ((useful, preferences.useful), (needless, preferences.not_needed)):
            if index >= len(source):
                continue
            line = " ".join(source[index].split())
            if not line or used + len(line) + 2 > budget:
                continue
            used += len(line) + 2
            kind.append(line)
    if not useful and not needless:
        return None
    lines = [PREFERENCES_HEAD]
    if useful:
        lines.append("useful: " + "; ".join(useful))
    if needless:
        lines.append("not needed: " + "; ".join(needless))
    return "\n".join(lines)


def owner_wants(value: object) -> OwnerWants | None:
    """The judge's answer about the household's examples, or None when it gave none."""
    said = str(value or "").strip().lower()
    if said in ("yes", "no", "unsure"):
        return "yes" if said == "yes" else "no" if said == "no" else "unsure"
    return None


def _with_owner_wants(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of an answer schema that also asks `owner_wants`."""
    copied = {
        **schema,
        "properties": dict(schema["properties"]),
        "required": list(schema["required"]),
    }
    copied["properties"]["owner_wants"] = OWNER_WANTS_SCHEMA
    copied["required"].insert(-1, "owner_wants")
    return copied


def _persons(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return max(0, int(value))


CONTEXT_RETRY_SCALE = 0.8  # a prompt over the server's context: images this much smaller


def smaller_side(exc: VlmError, side: int, attempts: int) -> int | None:
    """After a refusal for context size (llama-server: "exceeds the available context
    size"), the image side for one more try; None for any other error or a second one."""
    text = str(exc).lower()
    if attempts != 1 or not ("context size" in text or "exceed_context" in text):
        return None
    return max(256, int(side * CONTEXT_RETRY_SCALE))


def _frame_time(value: object, frames: FrameSet) -> float | None:
    """The time in the clip of frame number `value` (1-based), when known."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 1:
        return None
    timed = frames.timed()
    index = int(value) - 1
    return timed[index][1] if index < len(timed) else None


def scene_captions(frames: int) -> list[str]:
    """The line right before each of the clip's frames when reference photos come first."""
    head = f"THE SCENE: the camera's {frames} frame(s) of the event, in time order.\n"
    return [f"{head if n == 1 else ''}Scene frame {n} of {frames}" for n in range(1, frames + 1)]


def layout(
    clip: list[bytes],
    references: list[ReferenceFace],
    vehicles: list[VehicleReference] | None = None,
) -> tuple[list[bytes], list[str] | None]:
    """The images of a call and the caption before each: the clip's frames alone, or
    the reference photos first (the household's faces, then its vehicles, ADR-0032),
    then the scene's frames, every picture labelled."""
    vehicles = vehicles or []
    if not references and not vehicles:
        return clip, None
    total = len(references) + len(vehicles)
    images = [face.jpeg for face in references] + [v.jpeg for v in vehicles] + clip
    captions = (
        (reference_captions(references, total=total) if references else [])
        + vehicle_captions(vehicles, start=len(references) + 1, total=total)
        + scene_captions(len(clip))
    )
    return images, captions


def reference_block(
    faces: list[ReferenceFace], vehicles: list[VehicleReference], frames: int
) -> str:
    """What the judge is told about the reference photos before the scene ("" for none)."""
    if faces:
        return references_text(
            faces, frames, then=reference_text(vehicles, after_faces=True) if vehicles else ""
        )
    if vehicles:
        return f"{reference_text(vehicles, after_faces=False)} {scene_text(frames)}"
    return ""


def _subject_numbers(value: object, count: int) -> list[int] | None:
    """The frame numbers (1-based) the judge said show its subject, clearest first, only
    those that exist; None when it did not answer the question at all (an older prompt)."""
    if not isinstance(value, list):
        return None
    numbers: list[int] = []
    for number in value:
        if isinstance(number, bool) or not isinstance(number, int | float):
            continue
        if 1 <= int(number) <= count and int(number) not in numbers:
            numbers.append(int(number))
    return numbers


def _confidence(value: object) -> float | None:
    if isinstance(value, int | float):
        return min(1.0, max(0.0, float(value)))
    return None


@dataclass(frozen=True)
class _Prompt:
    prefix: str  # the policy: the same on every call (a vendor's prompt cache)
    text: str
    schema: dict[str, Any]
    schema_name: str
    examples: str | None  # the household's examples, when told

    @property
    def chars(self) -> int:
        return len(SYSTEM_PROMPT) + len(self.text)


@dataclass
class VlmJudge:
    """`name` is `vlm-local` or `vlm-cloud`: the id on the command line and in reports.

    Every backend hears the same words: the policy first (the part that is the same on
    every call, which a vendor with a prompt cache may cache), then the clip's facts and
    the answer instructions, then the frames."""

    client: VisionClient
    frames_per_call: int = 4
    cache_dir: Path | None = None
    language: str | None = None  # of the one-line description; None: the model's English
    # The household's own names and reference face crops, shared with a cloud judge only
    # when it opted in (`understanding.vlm.cloud.share_identities`, ADR-0029); None: no
    # name and no face of anyone goes with the frames.
    identities: ReferenceFaces | None = None
    # The household's own vehicles (ADR-0032): every judge hears their descriptions on
    # their cameras; plates go to a local model, and with `identities` (the household
    # shares with this cloud judge) plates and reference photos go too.
    vehicles: HouseholdVehicles | None = None
    # The household's examples of useful and not needed alerts (ADR-0033), at most this
    # many characters of them; 0: none are told, and `owner_wants` is not asked
    preference_chars: int = 0
    # A local model's slot holds the prompt and the answer (vidette.vlm.slotbudget): the
    # frames are made smaller, and the optional text left out, so the answer has room
    budget: SlotBudget | None = None

    @property
    def name(self) -> str:
        return f"vlm-{self.client.endpoint.backend.value}"

    @property
    def description(self) -> str:
        endpoint = self.client.endpoint
        return f"VLM {endpoint.model} at {endpoint.host}, {self.frames_per_call} frames"

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        with tempfile.TemporaryDirectory(prefix="vidette-frames-") as tmp:
            return await self._judge(case, policy, Path(tmp))

    async def _judge(self, case: Case, policy: PolicyText, tmp: Path) -> Verdict:
        endpoint = self.client.endpoint
        try:
            frames = await frame_set(case, self.frames_per_call, work_dir=self.cache_dir or tmp)
            clip = await to_jpegs(frames.paths, max_side=endpoint.max_image_side)
        except (MediaToolError, OSError) as exc:
            return Verdict(alert=False, abstained=True, rationale=f"no frames: {exc}")
        if not clip:
            return Verdict(alert=False, abstained=True, rationale="no frames to look at")
        local = endpoint.backend is VlmBackend.local
        shared = self.identities is not None and not local
        # in test mode the household counts as strangers: no photo of them goes along
        faces = shared and not case.household_unknown
        references = self.identities.get() if self.identities is not None and faces else []
        vehicles = self.vehicles.at(case.incident.camera) if self.vehicles is not None else []
        photos = await self.vehicles.references(vehicles) if self.vehicles and shared else []

        def compose(told: Case) -> _Prompt:
            return self._prompt(
                told, policy, frames, len(clip), backend=endpoint.backend, shared=shared,
                references=references, photos=photos, vehicles=vehicles,
            )  # fmt: skip

        prompt = compose(case)
        budget = self.budget if local else None
        key = case.incident.camera
        sizes = [size for size in (jpeg_size(image) for image in clip) if size is not None]
        side = endpoint.max_image_side
        if budget is not None:  # room for the answer in the local model's slot
            side, fits = budget.side(key, prompt.chars, sizes, endpoint.max_image_side)
            if not fits and (case.context or prompt.examples):
                # the least valuable text goes before the frames get smaller still: the
                # other cameras' hint and the household's examples, never a rule
                prompt = compose(replace(case, context=None, preferences=None))
                side, fits = budget.side(key, prompt.chars, sizes, endpoint.max_image_side)
            budget.tight += 0 if fits else 1
            if side < endpoint.max_image_side:
                try:
                    clip = await to_jpegs(frames.paths, max_side=side)
                    budget.shrunk += 1
                except (MediaToolError, OSError):
                    side = endpoint.max_image_side
        images, captions = layout(clip, references, photos)
        calls = 0
        while True:
            try:
                answer = await self.client.ask(
                    system=SYSTEM_PROMPT,
                    text=prompt.text,
                    images=images,
                    schema=prompt.schema,
                    schema_name=prompt.schema_name,
                    cache_prefix=prompt.prefix,
                    captions=captions,
                )
                break
            except VlmError as exc:
                calls += 1 if exc.sent else 0
                retry = smaller_side(exc, side, calls)
                if budget is not None and exc.prompt_tokens is not None:
                    sent = [s for s in (jpeg_size(image) for image in clip) if s is not None]
                    budget.learn(
                        key, exc.prompt_tokens, prompt.chars, sent, context=exc.context_tokens
                    )
                    if calls == 1 and exc.context_tokens is not None:
                        # refused, or cut off with the slot full: as small as needs be
                        fitted, _fits = budget.side(key, prompt.chars, sizes, side)
                        retry = fitted if fitted < side else retry
                if retry is not None and retry < side:
                    # the slot is too small for this prompt: the same frames, smaller
                    logger.info("%s: %s; retrying at %d px", self.name, exc, retry)
                    try:
                        clip = await to_jpegs(frames.paths, max_side=retry)
                        images, captions = layout(clip, references, photos)
                        side = retry
                        continue
                    except (MediaToolError, OSError):
                        pass
                logger.info("%s abstained on %s: %s", self.name, case.incident.key, exc)
                return Verdict(
                    alert=False,
                    abstained=True,
                    rationale=f"{exc.kind}: {exc}",
                    vlm_calls=calls,
                    images_sent=len(images) * calls,
                    error=exc.kind,
                    model=endpoint.model,
                )
        if budget is not None:
            sent = [s for s in (jpeg_size(image) for image in clip) if s is not None]
            budget.learn(key, answer.tokens_in, prompt.chars, sent)
        examples = prompt.examples
        measured: dict[str, Any] = {
            "vlm_calls": answer.calls + calls,
            "images_sent": answer.images,
            "latency_s": answer.latency_s,
            "tokens_in": answer.tokens_in,
            "tokens_out": answer.tokens_out,
            "cost_usd": answer.usd,
            "model": answer.model,
        }
        if examples:  # only ever lowers an alert, and never a protected one (ADR-0033)
            measured["owner_wants"] = owner_wants(answer.data.get("owner_wants"))
        if policy.levels:
            return self._level_verdict(
                answer.data, policy, measured, frames, vehicles=vehicles, people=case.people,
                at=case.incident.started_at,
            )  # fmt: skip
        decision = str(answer.data.get("decision", "")).lower()
        label = answer.data.get("label")
        description = answer.data.get("description")
        unsure = decision not in ("alert", "silent")
        return Verdict(
            alert=decision == "alert",
            abstained=unsure,
            label=str(label)[:80] if label else None,
            confidence=_confidence(answer.data.get("confidence")),
            rationale=(
                f"unsure: {description or 'the frames do not show enough'}"[:400]
                if unsure
                else (str(description)[:400] if description else None)
            ),
            **measured,
        )

    def _prompt(
        self,
        case: Case,
        policy: PolicyText,
        frames: FrameSet,
        count: int,
        *,
        backend: VlmBackend,
        shared: bool,
        references: list[ReferenceFace],
        photos: list[VehicleReference],
        vehicles: list[HouseholdVehicle],
    ) -> _Prompt:
        """The words of one call: the policy first (the part every call shares), then the
        clip's facts and the answer's instructions."""
        local = backend is VlmBackend.local
        facts = case_facts(
            case,
            count,
            backend=backend,
            quiet=policy.known_people == "quiet" and not policy.levels,
            timing=frames,
            share_names=shared,
        )
        if vehicles:
            facts += "\n" + vehicles_text(vehicles, plates=local or shared)
        if references or photos:  # before the scene, apart from it, every picture labelled
            facts += "\n" + reference_block(references, photos, count)
        examples = preferences_block(case.preferences, self.preference_chars)
        if examples:  # after the facts, under its own heading: never part of the policy
            facts += "\n\n" + examples
        sentence = "one sentence about what is visible"
        persons = (
            "persons (different people in the scene frames only, never the reference "
            "photos, 0 if none)"
            if references or photos
            else "persons (different people over all frames, 0 if none)"
        )
        if self.language:
            sentence += f", in {self.language}"
        prefix = f'Policy "{policy.name}": {" ".join(policy.description.split())}\n\n'
        if policy.levels:
            prefix += f"{levels_block(policy)}\n\n"
            text = prefix + (
                f"{facts}\n\n"
                "Answer with JSON: scenario (an id above, or unsure), description "
                f"({sentence}), {persons}, "
                "first_person_frame (first frame with a person, 0 if none), subject_frames "
                "(frames that clearly show your scenario's person, animal or vehicle, clearest "
                "first; [] if none), "
                + (f"{VEHICLE_ANSWER}, " if vehicles else "")
                + (f"{OWNER_WANTS}, " if examples else "")
                + "confidence (0 to 1)."
            )
            schema = levels_schema(policy, vehicles=bool(vehicles))
            schema_name = "level_verdict"
        else:
            text = prefix + (
                f"{facts}\n\n"
                "Answer with JSON: decision (alert, silent or unsure), label (a short "
                f"snake_case name for what happened), description ({sentence}), "
                + (f"{OWNER_WANTS}, " if examples else "")
                + "confidence (0 to 1)."
            )
            schema, schema_name = VERDICT_SCHEMA, "verdict"
        if examples:
            schema = _with_owner_wants(schema)
        return _Prompt(prefix, text, schema, schema_name, examples)

    @staticmethod
    def _level_verdict(
        data: dict[str, Any],
        policy: PolicyText,
        measured: dict[str, Any],
        frames: FrameSet,
        *,
        vehicles: list[HouseholdVehicle] | None = None,
        people: PeopleReport | None = None,
        at: float | None = None,
    ) -> Verdict:
        scenario = str(data.get("scenario", "")).strip().lower()
        description = data.get("description")
        vehicle = vehicle_answer(data.get("household_vehicle"), vehicles or [])
        if vehicle is not None:
            measured = {**measured, "household_vehicle": vehicle}
        known = {sid for level in policy.levels for sid, _ in level.scenarios}
        if scenario not in known and scenario != OTHER_SCENARIO:
            said = "unsure" if scenario == "unsure" else f"unknown scenario '{scenario[:40]}'"
            return Verdict(
                alert=False,
                abstained=True,
                label=None,
                rationale=f"{said}: {description or 'the frames do not show enough'}"[:400],
                **measured,
            )
        level = policy.scenario_level(scenario)
        subject = _subject_numbers(data.get("subject_frames"), len(frames.paths))
        if level is not None and level.alerts and subject is not None and not subject:
            # an alert with no frame that shows it is an assumption: no alert (ADR-0017)
            return Verdict(
                alert=False,
                abstained=True,
                label=None,
                rationale=(
                    f"unsure: named {scenario} but pointed at no frame that shows it; "
                    f"{description or ''}"
                ).strip("; ")[:400],
                **measured,
            )
        verdict = Verdict(
            alert=level is not None and level.alerts,
            label=scenario,
            level=None if level is None else level.name,
            persons=_persons(data.get("persons")),
            person_at_s=_frame_time(data.get("first_person_frame"), frames),
            subject_at_s=[
                at for at in (_frame_time(n, frames) for n in subject or []) if at is not None
            ],
            confidence=_confidence(data.get("confidence")),
            rationale=str(description)[:400] if description else None,
            **measured,
        )
        # someone at one of the household's vehicles: the policy's rule (ADR-0032)
        return apply_rule(policy, verdict, people, shown=subject is None or bool(subject), at=at)


def vlm_judge(config: VidetteConfig, backend: VlmBackend, client: VisionClient) -> VlmJudge:
    """The judge for `backend` as the service, `vidette telegram try` and `vidette eval
    alerts` all build it: the config's frames and language, the household's vehicles
    (ADR-0032), and for a cloud judge the household's names and reference faces when it
    opted in (ADR-0029)."""
    vlm = config.understanding.vlm
    identities = None
    cloud = vlm.cloud
    if backend is VlmBackend.cloud and cloud is not None and cloud.share_identities:
        identities = references_for(config.people, cloud.reference_faces)
    household = config.understanding.household
    preferences = config.understanding.preferences
    chars = preferences.cloud_chars if backend is VlmBackend.cloud else preferences.local_chars
    return VlmJudge(
        client=client,
        frames_per_call=vlm.frames_per_call,
        language=vlm.language,
        identities=identities,
        vehicles=HouseholdVehicles(household) if household.vehicles else None,
        preference_chars=chars if preferences.enabled else 0,
        budget=SlotBudget() if backend is VlmBackend.local else None,
    )
