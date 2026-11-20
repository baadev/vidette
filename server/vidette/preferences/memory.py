"""The short list of examples both judges hear per camera (ADR-0033).

From the household's ratings of the last `recency` days: the judge's own one-line
descriptions of alerts rated useful, and of alerts rated not useful for a reason that
says the description was about something not needed (right but not needed, passers-by,
their own car, a car driving past). Never a description the household called wrong,
never "one of us" (a stranger looks the same to a judge: the face check tells them
apart), never a staged test. Newest first, at most `examples` of each kind per camera,
each at most `example_chars`, with "day" or "night" in front.

Nothing but those words goes to a judge: no image, no event id, no time. Names of the
household and of familiar people, and anything that looks like a number plate, are
replaced before a judge hears them, so a judge never learns a name it is not told
already (a cloud judge without `share_identities` is told none).

The list is read from the database when a judge asks and kept for a minute; a new
rating clears it at once (`forget`).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from vidette.core.config import PreferencesConfig, VidetteConfig
from vidette.db import Database, EventRow
from vidette.preferences.guard import is_night
from vidette.preferences.ratings import Rating, read
from vidette.telegram.routing import alerting_verdict, said
from vidette.verdicts.base import PreferenceText

TTL_S = 60.0
# A number plate in a judge's description: capital letters and at least two digits in up
# to three groups ("XYZ 123", "A123BC 77", "AB-1234", "123 XYZ"); ordinary words never match.
_L, _D = "[A-ZА-ЯЁ]", r"\d"
_PLATE_RE = re.compile(
    rf"(?<!\w)(?:{_L}{{1,3}}[ -]?{_D}{{2,4}}(?:[ -]?{_L}{{1,3}})?(?:[ -]?{_D}{{2,3}})?"
    rf"|{_D}{{2,4}}[ -]?{_L}{{2,3}}(?:[ -]?{_D}{{2,3}})?)(?!\w)"
)
SOMEONE = "someone"
PLATE = "a plate"
NamesSource = Callable[[], Iterable[str]]


@dataclass(frozen=True)
class Example:
    camera: str
    kind: str  # "useful" | "not_needed"
    text: str  # "day, a person tries the gate", scrubbed and short
    at: float  # when it was rated (or the event, for old answers without a time)
    event_id: str


def scrub(text: str, names: Iterable[str]) -> str:
    """The description without names and plates (see the module docs)."""
    for name in sorted({n.strip() for n in names if n and len(n.strip()) >= 2}, key=len)[::-1]:
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", SOMEONE, text, flags=re.IGNORECASE)
    return _PLATE_RE.sub(PLATE, text)


def shorten(text: str, limit: int) -> str:
    text = " ".join(text.split()).rstrip(".")
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:")
    return f"{cut}…"


def example_of(
    row: EventRow, rating: Rating, settings: PreferencesConfig, names: Iterable[str]
) -> Example | None:
    """The example one rated event makes, if any."""
    kind = rating.example
    if kind is None or row.state != "confirmed":
        return None
    description = said(alerting_verdict(row.intent, row.policy))
    if not description:
        return None
    when = "night" if is_night(settings, row.started_at) else "day"
    text = shorten(f"{when}, {scrub(description, names)}", settings.example_chars)
    return Example(row.camera, kind, text, rating.at or row.started_at, row.id)


def examples_from(
    rows: Iterable[EventRow], settings: PreferencesConfig, names: Iterable[str]
) -> dict[str, PreferenceText]:
    """Each camera's examples from rated events (pure; `PreferenceMemory` reads them)."""
    names = list(names)
    found: list[Example] = []
    for row in rows:
        review = (row.intent or {}).get("review")
        rating = read(review if isinstance(review, Mapping) else None, row.feedback)
        if rating is None:
            continue
        example = example_of(row, rating, settings, names)
        if example is not None:
            found.append(example)
    by_camera: dict[str, dict[str, list[str]]] = {}
    for example in sorted(found, key=lambda e: -e.at):
        kinds = by_camera.setdefault(example.camera, {"useful": [], "not_needed": []})
        listed = kinds[example.kind]
        if example.text not in listed and len(listed) < settings.examples:
            listed.append(example.text)
    return {
        camera: PreferenceText(tuple(kinds["useful"]), tuple(kinds["not_needed"]))
        for camera, kinds in by_camera.items()
    }


class PreferenceMemory:
    """The examples per camera for the verdict worker, read from the database."""

    def __init__(
        self,
        config: VidetteConfig,
        db: Database,
        *,
        names: NamesSource | None = None,
        clock: Callable[[], float] = time.time,
        ttl_s: float = TTL_S,
    ) -> None:
        self._settings = config.understanding.preferences
        self._db = db
        self._names = names or (lambda: ())
        self._clock = clock
        self._ttl_s = ttl_s
        self._cache: dict[str, PreferenceText] | None = None
        self._read_at = 0.0

    @property
    def enabled(self) -> bool:
        return self._settings.enabled

    def forget(self) -> None:
        """A rating changed: the next judge reads the examples again."""
        self._cache = None

    async def snapshot(self) -> dict[str, PreferenceText]:
        now = self._clock()
        if self._cache is None or now - self._read_at > self._ttl_s:
            rows = await self._db.feedback_events(since_ts=now - self._settings.recency_s)
            self._cache = examples_from(rows, self._settings, self._names())
            self._read_at = now
        return self._cache

    async def for_camera(self, camera: str) -> PreferenceText | None:
        if not self._settings.enabled:
            return None
        found = (await self.snapshot()).get(camera)
        return found if found else None
