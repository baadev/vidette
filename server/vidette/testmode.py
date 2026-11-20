"""Test mode: for a few minutes the household counts as strangers, so a staged test wakes
someone (docs/telegram.md#test-mode).

`known_people: quiet`, an `unless_known` level and the household-vehicles rule keep the
household's own comings and goings from waking anyone. They keep the household's staged
tests quiet too: one of us trying the door, the gate or a car. `/test` (`/тест`) lifts
that for 15 minutes, or 60:

    /test ─▶ `test_mode` in the database meta: {"since", "until", "chat", "thread"}
             (survives a restart, like the paid model's off switch)
    an event that started in [since, until] ─▶ judged and routed as if nobody enrolled
             had been recognised, on every camera:
        - the judge hears the face check with the household as readable faces that
          match nobody enrolled, sees no reference photo of them (ADR-0029) and is not
          told a `known_people: quiet` rule;
        - the household-vehicles rule (ADR-0032) reads them as strangers;
        - an `unless_known` level, and the night protection of a learned preference
          (ADR-0033), count them as not recognised;
        - a face too small to tell and a familiar neighbour count as they always do;
      the event keeps `intent.test_mode` {"since", "until"}; its alert says
      "🧪 Test mode until 21:15"; its rating is a staged test's, kept apart: no label,
      no example for the judges, no suggestion, no calibration mark, not in the useful
      rate of /status or in `vidette eval alerts`
    until ─▶ off by itself, and the bot says so in one line; `/test stop` ends it early

The face check's report kept on the event is what it found: the alert still says who it
was. Only what decides who wakes reads the household as strangers.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from vidette.people.report import PeopleReport

if TYPE_CHECKING:
    from vidette.vlm.budget import MetaStore

KEY = "test_mode"  # the database meta key
# /test, and the same in the bot's language (Telegram registers Latin commands only)
COMMAND_WORDS = frozenset({"test", "тест"})
MINUTES = (15, 60)  # what can be picked; the first is the default
STOP_WORDS = frozenset({"stop", "off", "стоп", "выкл", "выключить"})
_MINUTES_RE = re.compile(r"(\d{1,3})\s*(?:m|min|мин|минут)?")


@dataclass(frozen=True)
class Window:
    """One test: from `since` to `until` (epoch seconds), started from `chat` (in
    `thread`); `said_end`: the bot said it is over (or it was stopped with a reply)."""

    since: float
    until: float
    chat: int | None = None
    thread: int | None = None
    said_end: bool = False

    def covers(self, at: float) -> bool:
        """An event that started at `at` is part of this test."""
        return self.since <= at <= self.until

    def on(self, now: float) -> bool:
        return self.since <= now < self.until

    def record(self) -> dict[str, float]:
        """What an event of this test keeps (`intent.test_mode`)."""
        return {"since": round(self.since, 3), "until": round(self.until, 3)}

    @classmethod
    def parse(cls, raw: str | None) -> Window | None:
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        since, until = data.get("since"), data.get("until")
        if not isinstance(since, int | float) or not isinstance(until, int | float):
            return None
        chat, thread = data.get("chat"), data.get("thread")
        return cls(
            float(since), float(until),
            chat=chat if isinstance(chat, int) else None,
            thread=thread if isinstance(thread, int) else None,
            said_end=data.get("said_end") is True,
        )  # fmt: skip


class TestMode:
    """The switch, read once at the start and kept in memory: the verdict worker asks it
    for every event, the bot turns it on and off (see the module docs)."""

    __test__ = False  # not a pytest class

    def __init__(self, store: MetaStore, *, clock: Callable[[], float] = time.time) -> None:
        self._store = store
        self._clock = clock
        self._window: Window | None = None

    async def load(self) -> None:
        """The last test as stored (call once the database is open)."""
        self._window = Window.parse(await self._store.get_meta(KEY))

    @property
    def window(self) -> Window | None:
        """The last test, also once it is over (its events may still be judged)."""
        return self._window

    def active(self) -> Window | None:
        """The test going on now, if any."""
        window = self._window
        return window if window is not None and window.on(self._clock()) else None

    def covering(self, at: float) -> Window | None:
        """The test an event that started at `at` belongs to, if any."""
        window = self._window
        return window if window is not None and window.covers(at) else None

    async def start(self, minutes: int, *, chat: int | None, thread: int | None) -> Window:
        """On for `minutes` from now; a test going on keeps its start."""
        now = self._clock()
        going = self.active()
        since = going.since if going is not None else now
        return await self._save(Window(since, now + minutes * 60.0, chat=chat, thread=thread))

    async def stop(self) -> Window | None:
        """Off now; None when it was not on. The reply to the stop says it is over."""
        going = self.active()
        if going is None:
            return None
        return await self._save(replace(going, until=self._clock(), said_end=True))

    async def end_said(self) -> None:
        if self._window is not None and not self._window.said_end:
            await self._save(replace(self._window, said_end=True))

    async def _save(self, window: Window) -> Window:
        await self._store.set_meta(KEY, json.dumps(asdict(window)))
        self._window = window
        return window


# --- the events of a test -------------------------------------------------------------------


def record(intent: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """`intent.test_mode` of an event of a test, else None."""
    found = (intent or {}).get(KEY)
    if isinstance(found, Mapping) and isinstance(found.get("until"), int | float):
        return found
    return None


def is_test(intent: Mapping[str, Any] | None) -> bool:
    return record(intent) is not None


def until(intent: Mapping[str, Any] | None) -> float | None:
    """When the test an event belongs to ends (its alert says so), else None."""
    found = record(intent)
    return None if found is None else float(found["until"])


def household_unknown(report: PeopleReport) -> PeopleReport:
    """The report with everyone recognised as enrolled turned into a readable face that
    matches nobody enrolled: no person, no name. Faces too small to tell, strangers and
    familiar people stay as they are."""
    seen = [
        person.model_copy(
            update={"status": "unknown", "person": None, "name": None, "closest": None}
        )
        if person.status == "known"
        else person
        for person in report.seen
    ]
    return report.model_copy(update={"seen": seen})


def alerting_people(intent: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """`intent.people` as what decides who wakes reads it (routing's `known_only`, the
    night protection): with the household as strangers for an event of a test. None
    without a report, or one of a test that cannot be read (that wakes)."""
    people = (intent or {}).get("people")
    if not isinstance(people, Mapping) or "seen" not in people:
        return None
    if not is_test(intent):
        return people
    try:
        report = PeopleReport.model_validate(people)
    except ValidationError:
        return None
    return household_unknown(report).model_dump(mode="json")


def minutes_from(words: str) -> int | str | None:
    """What follows `/test`: a number of minutes it offers (`MINUTES`), "stop", or None
    (the default) for nothing; any other word is returned as it is, to be refused."""
    word = words.strip().lower()
    if not word:
        return None
    if word in STOP_WORDS:
        return "stop"
    number = _MINUTES_RE.fullmatch(word)
    if number is not None and int(number.group(1)) in MINUTES:
        return int(number.group(1))
    return words.strip()


__all__ = [
    "COMMAND_WORDS",
    "KEY",
    "MINUTES",
    "TestMode",
    "Window",
    "alerting_people",
    "household_unknown",
    "is_test",
    "minutes_from",
    "record",
    "until",
]
