"""A second opinion before "probably the same person" (ADR-0023).

Similar clothes are a weak cue. On a test deployment an animal on a staircase, which the
detector had half taken for a person, "matched" a passer-by's clothes four minutes
earlier at 0.97, and the alert said they were probably the same person. So before a link
says that, the judge's own model gets the two best person crops (the alert's first) and
one question: the same person, yes, no or unsure. Only "yes" keeps the link; "no",
"unsure", a failure, a timeout or no model leave "at the same time".

It belongs to the opt-in clothing cue (`incident.look`, ADR-0022) and to nothing else:
the crops go only to the model that already judges these cameras' frames, are never
stored, and only the answer is kept on the link.
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from pathlib import Path
from typing import Any, Literal

from vidette.ffmpeg import MediaToolError, extract_frame
from vidette.triage.track import Sighting
from vidette.vlm.client import VisionClient

Opinion = Literal["yes", "no", "unsure"]
CROP_SIDE = 512  # px, the long side of each crop: two small images keep the call cheap
MARGIN = 0.35  # of the box's width (each side) and of its height (above and below)

# Every token is paid on a shared slot that holds about 2000: short, each rule once.
SYSTEM_PROMPT = (
    "You compare two pictures from two cameras of one home, taken minutes apart. Each is "
    "cropped around something a detector took for a person. Say whether both show the same "
    "person. Compare only what is visible: clothes and their colours, shoes, bags or other "
    "things carried. Night pictures are often grey infrared, which hides colours. If either "
    "picture shows no person (an animal, a shadow, an object), answer no. If they are too "
    "small, blurred or dark to tell, answer unsure; do not guess. Never guess gender, age "
    "or ethnicity."
)

SAME_PERSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"same_person": {"type": "string", "enum": ["yes", "no", "unsure"]}},
    "required": ["same_person"],
    "additionalProperties": False,
}


def question(cameras: tuple[str, str], gap_s: float) -> str:
    """The user turn: which picture is which, and how far apart they were."""
    minutes = abs(gap_s) / 60
    when = "earlier" if gap_s < 0 else "later"
    apart = f"about {minutes:.0f} min {when}" if minutes >= 1 else "within a minute"
    return (
        f"Picture 1: camera {cameras[0]}. Picture 2: camera {cameras[1]}, {apart}. "
        "Is it the same person?"
    )


def opinion_of(data: dict[str, Any]) -> Opinion:
    """The answer, leniently: anything but a clear yes or no is unsure."""
    said = str(data.get("same_person") or "").strip().lower()
    if said in ("yes", "no"):
        return "yes" if said == "yes" else "no"
    return "unsure"


async def same_person(
    client: VisionClient, first: bytes, second: bytes, *, cameras: tuple[str, str], gap_s: float
) -> Opinion:
    """One model call; VlmError (budget, timeout, network, a bad answer) propagates."""
    answer = await client.ask(
        system=SYSTEM_PROMPT,
        text=question(cameras, gap_s),
        images=[first, second],
        schema=SAME_PERSON_SCHEMA,
        schema_name="same_person",
    )
    return opinion_of(answer.data)


def crop_box(box: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """The person's box with room around it, inside the frame (fractions)."""
    x, y, w, h = box
    left, top = max(0.0, x - MARGIN * w), max(0.0, y - MARGIN * h)
    right, bottom = min(1.0, x + w + MARGIN * w), min(1.0, y + h + MARGIN * h)
    return left, top, max(0.01, right - left), max(0.01, bottom - top)


def best(sightings: list[Sighting]) -> Sighting | None:
    """The clearest view of the person: the largest box, the surer one on a tie."""
    return max(sightings, key=lambda s: (s.area, s.score), default=None)


async def person_crop(
    video: Path, sighting: Sighting, *, max_side: int = CROP_SIDE, work_dir: Path | None = None
) -> bytes | None:
    """The JPEG of one sighting's person with some room around them; None when the frame
    cannot be read."""
    temp = Path(tempfile.mkdtemp(prefix="vidette-same-", dir=work_dir))
    try:
        path = await extract_frame(
            video, sighting.t, temp / "crop.jpg", max_side=max_side, crop=crop_box(sighting.box)
        )
        return path.read_bytes()
    except (MediaToolError, OSError):
        return None
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(temp)
