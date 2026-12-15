"""The verdict worker: a closed incident, the policies for its camera, one VLM verdict each.

    incident.closed ──▶ policies for the camera ──▶ VLM judge (selected backend)
                                                        │
             event.confirmed ◀── any policy alerts ─────┤ (notifications fire here)
             event.dismissed ◀── every policy silent ───┤ (kept, searchable, quiet)
             stays observed  ◀── every policy abstains ─┘ (an incident without a
                                                           verdict never notifies)

Early windows (`incident.updated` with `partial`, a clip folder's `.early/`): the first
seconds of a recording still in progress, judged at once. An early alert confirms the
event right away; anything else leaves it observed. The whole clip is judged when it
closes, after an early alert too, and its verdict replaces the early one:

    early alert ── event.confirmed (the bot alerts) ─▶ clip: alert   ── event.updated
                                                       clip: silent  ── event.dismissed
                                                       clip: no verdict ── event.updated
    early silent ─ stays observed ─────────────────▶ clip judged as usual

What it judges with: the backend chosen on the System page (or the config); with `none`
nothing is judged and incidents stay `observed`. Frames: chosen once from the clip where
the picture changed (vidette.verdicts.frames), else a clip folder's key frames, else
frames from Frigate's recordings over the incident (snapshots when the camera does not
record), else the cached snapshot. `intent.timeline` keeps when each stage happened.

Guards, in the spirit of the prime directives:
- one incident at a time; the VLM's own budget, pace and timeout apply (vidette.vlm);
- only incidents that ended in the last `max_age_s` (15 min) are judged, so a restart, a
  Frigate replay or a clip-folder backfill never turns into a burst of old alerts;
- an event that is no longer `observed` is never judged again, except the whole clip of
  an event an early window confirmed;
- that whole clip (the alert already promised it, "the whole clip comes in this
  message") goes first of all, before any other clip, and is never lost: when the judge
  does not finish it within `alert_clip_wait_s` (2 min), is switched off, finds it too
  old or fails, it is released as it is (`event.updated` with `intent.final.why`), the
  bot attaches it, and a verdict that comes later still edits the alert;
- `sensitivity` sets how sure the model must be before an alert counts: relaxed 0.75,
  balanced 0.5, paranoid any; below it the policy counts as silent;
- nothing here can crash the loop: failures become rate-limited `verdict.failed` events.

Calibration (docs/calibration.md, ADR-0020): an alert of a scenario that a step of
calibration made quieter on this camera is still confirmed, with `intent.calibration`
saying so; the bot sends it to the digest. An early window such a step holds back waits
for the whole clip.

The pre-filter (docs/prefilter.md, ADR-0021): with `understanding.triage` on, every
incident is looked at before it waits (an object detector and the clip's own motion
facts) and gets a class, kept on the event as `intent.triage`:

    now    people, moving vehicles, anything half-seen: judged first, newest first
    later  judged only while the model's slot is idle; after `later_max_age` it leaves
           the queue (deep analysis may still take it)
    skip   never judged: nobody there (light change, tiny or the usual movement), or an
           early window with nobody yet; the event stays observed with the reason

Without it every incident is `now`, as before.

Two judges (docs/cloud-judge.md, ADR-0027): in `understanding.judge.mode: compare` the
cloud's verdict on a clip with a person counts at once and the local model's opinion
follows. The whole clip waits for it in a queue of its own (`second_opinion`, one at a
time, the alerts first, then the newest; the local model's slot and pace apply); its
verdict is weighed with the cloud's (`decides: either`) or only kept next to it
(`decides: cloud`: the first verdict stands, one alert per event), and:

    the event is an alert ─────────────── event.updated (the alert shows both opinions)
    dismissed or undecided, now an alert ─ event.confirmed (a late alert, both opinions;
                                          `decides: either` only)
    undecided, now a verdict ───────────── event.dismissed (`decides: either` only)
    too old (`max_age_s`) or failed ────── the opinion is "no answer"; an alert is edited

Early windows get no second opinion: their whole clip does.

Two lanes (ADR-0036): with two judges, a clip the cloud judges first (a candidate) never
waits behind one the local model judges. The judge loop runs once per lane: the `cloud`
lane takes the candidates, the `local` lane everything else, each newest first by the
pre-filter's rank; one event is never judged in both at once (an early window and its
whole clip share a key), and the face check takes one clip at a time, the cloud lane's
first. With one judge (or `decides: local`, where the local verdict is awaited anyway)
there is one lane, as before.

Known people (docs/people.md): with a face check configured, the incident's frames go
through it once before the policies are judged. The report rides along to the judge
(names for a local model only) and is kept in the event's `intent.people`, with face
crops under `media_dir/faces/<event id>/` for the web app's confirm buttons. A failed
face check never blocks the verdict: it is recorded and the judge runs without it.

Test mode (vidette.testmode, `/test` in the bot): an event that started during a test is
judged with the household as strangers (the judge's facts, no reference photos of them,
no `known_people: quiet` rule; so the household-vehicles rule and the preference guard
read them too) and keeps `intent.test_mode`; the face check's own report is kept as it is.

Only the household (vidette.people.quiet, ADR-0037): an alert of a `known_people: quiet`
policy, at any level, goes to the digest (`intent.lowered`, `by: household`) when the face
check is sure everyone present is someone enrolled; an early window's such alert waits
for the whole clip. It comes before calibration and the learned preferences, and never
acts in test mode.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import heapq
import itertools
import logging
import math
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import ValidationError

from vidette import testmode
from vidette.calibration.service import Calibrator
from vidette.cameraai.evidence import camera_rule
from vidette.core.config import PolicyConfig, Sensitivity, VidetteConfig, VlmBackend, Wake
from vidette.core.events import EventState, InProcessEventBus, Subscription
from vidette.core.incidents import Incident
from vidette.db import Database, EventRow
from vidette.events.payload import canonical_payload
from vidette.ffmpeg import MediaToolError, extract_frame
from vidette.frigate.client import Frame
from vidette.incident.mode import IncidentMode
from vidette.people.check import CropWriter, PersonSource, crop_writer
from vidette.people.quiet import household_quiet
from vidette.people.report import PeopleReport
from vidette.preferences.guard import lowering
from vidette.preferences.memory import PreferenceMemory
from vidette.presence.service import PresenceJudging, presence_frames
from vidette.triage.rules import RANK_LATER, RANK_SKIP, Facts, TriageClass, rank, weak_boxes
from vidette.triage.service import Triager
from vidette.triage.track import Sighting, pack, person_track, stored_sightings
from vidette.verdicts.base import Case, FrameSet, Judge, PolicyText, Verdict, policy_text
from vidette.verdicts.frames import first_video, frame_set
from vidette.verdicts.routed import (
    RoutedJudge,
    arbitrate,
    first_stands,
    is_candidate,
    pending_local,
)
from vidette.verdicts.windows import (
    Window,
    activity_window,
    early_window,
    plan,
    real_times,
    window_frames,
)

logger = logging.getLogger(__name__)

MAX_AGE_S = 900.0
MIN_CONFIDENCE: dict[Sensitivity, float] = {s: s.min_confidence for s in Sensitivity}
ALBUM_MAX = 3  # frames kept for the alert's album: the subject, never an empty street
ALBUM_FACES = 2  # of those, at most this many best moments of faces
ALBUM_APART_S = 1.0  # two frames closer than this show the same moment
_ROW_WAIT_S = (0.05, 0.1, 0.2, 0.4, 0.8)  # the intake may still be writing the row
_FAILURE_EMIT_EVERY = 10

EmitCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
BackendResolver = Callable[[], Awaitable[VlmBackend]]
JudgeFactory = Callable[[VlmBackend], Judge]
SlotIdle = Callable[[VlmBackend], bool]
WAIT_FOR_SLOT_S = 2.0  # a later clip checks the slot again after this long
WARM_LOOKBACK_S = 86400.0  # the usual movement is rebuilt from this much history
ALERT_CLIP_WAIT_S = 120.0  # an early alert's whole clip waits no longer for its verdict
RANK_ALERT_CLIP = -1  # that clip comes before every pre-filter rank (triage.rules.rank)
# an early alert that waits for its whole clip (ADR-0045) goes out as it is when the clip is
# still being recorded this long after; once the clip is in, ALERT_CLIP_WAIT_S guards it
EARLY_HOLD_S = 60.0
HELD = "held"  # intent key: the early window's alert waiting for its whole clip
BUSY_WINDOWS = 3  # with other clips waiting, a long clip's windows stop after this many
UNANSWERED_LOOKBACK_S = 6 * 3600.0  # second opinions lost with a restart: looked for this far
Lane = Literal["cloud", "local", "all"]
ONE_LANE: Lane = "all"
_LANE: contextvars.ContextVar[Lane] = contextvars.ContextVar("verdict_lane", default=ONE_LANE)


class FaceCheck(Protocol):
    """The slice of PeopleCheck the worker uses."""

    async def check(
        self,
        case: Case,
        crops: CropWriter | None = None,
        persons: PersonSource | None = None,
    ) -> PeopleReport: ...


class IncidentHint(Protocol):
    """The slice of IncidentService the worker uses (ADR-0022)."""

    def active(self, at: float | None = None) -> IncidentMode | None: ...

    def context(self, camera: str, at: float) -> str | None: ...


class CameraAiHint(Protocol):
    """The cameras' own detectors (vidette.cameraai.watcher.CameraAiWatcher)."""

    def uses(self, camera: str) -> bool: ...

    @property
    def animal_max_person(self) -> float: ...

    async def evidence(
        self, camera: str, started_at: float, ended_at: float | None
    ) -> dict[str, Any] | None: ...


class PresenceHint(Protocol):
    """The presence watch (vidette.presence.service, ADR-0051): which clips start a
    watch, and which kept clip of a stay is judged."""

    def watches(self, camera: str) -> bool: ...

    def seen(self, incident: Incident, sightings: Sequence[Sighting]) -> bool: ...

    def judging(self, incident: Incident) -> PresenceJudging | None: ...

    def evidence(self, incident: Incident) -> dict[str, Any] | None: ...


class FrameSource(Protocol):
    """The slice of FrigateClient the worker uses (frames over an incident)."""

    async def incident_frames(
        self, incident: Incident, *, count: int = 4, height: int | None = 480
    ) -> list[Frame]: ...


@dataclass
class WorkerStatus:
    judged: int = 0
    confirmed: int = 0
    dismissed: int = 0
    undecided: int = 0  # every policy abstained: stays observed
    skipped_old: int = 0
    released: int = 0  # early alerts' whole clips sent without their own verdict
    held: int = 0  # early alerts that waited for their whole clip (ADR-0045)
    held_dropped: int = 0  # of those, the whole clip said it was no alert: nobody woken
    later_judged: int = 0  # judged while the slot was idle (pre-filter class `later`)
    later_expired: int = 0  # waited `later_max_age` without an idle slot
    second_given: int = 0  # second opinions the local model gave (ADR-0027)
    second_alerts: int = 0  # of those, alerts the first judge had not sent
    second_missed: int = 0  # second opinions never given (too old, failed, a restart)
    lowered: int = 0  # alerts a rule or the household's preference sent to the digest
    failed: int = 0
    last_judged_at: float | None = None
    last_error: str | None = None


@dataclass
class SecondOpinion:
    """A clip whose verdict waits for the local model's opinion (ADR-0027): what the first
    judge was given, so the second is given the same."""

    event_id: str
    incident: Incident
    case: Case
    planned: tuple[list[Sighting], list[Window], list[FrameSet]] | None
    results: list[tuple[PolicyConfig, Verdict]]
    backend: VlmBackend
    alert: bool  # the event is an alert already: its message waits for the line


class FaceTurns:
    """The face check for one clip at a time, as before there were two lanes (anonymous
    identities are assigned in turn: two checks at once could each start an identity for
    the same stranger); a clip of the cloud lane goes first when both lanes wait."""

    def __init__(self, check: FaceCheck) -> None:
        self.inner = check
        self._busy = False
        self._order = itertools.count()
        self._waiting: list[tuple[int, int, asyncio.Future[None]]] = []

    async def check(self, *args: Any, **kwargs: Any) -> PeopleReport:
        await self._take(0 if _LANE.get() == "cloud" else 1)
        try:
            result: PeopleReport = await self.inner.check(*args, **kwargs)
            return result
        finally:
            self._give()

    async def _take(self, priority: int) -> None:
        if not self._busy and not self._waiting:
            self._busy = True
            return
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._waiting, (priority, next(self._order), turn))
        try:
            await turn
        except asyncio.CancelledError:
            if turn.done() and not turn.cancelled():
                self._give()  # handed the turn while being cancelled: pass it on
            else:
                self._waiting = [w for w in self._waiting if w[2] is not turn]
                heapq.heapify(self._waiting)
            raise

    def _give(self) -> None:
        while self._waiting:
            _priority, _n, turn = heapq.heappop(self._waiting)
            if not turn.done():
                turn.set_result(None)  # the turn passes on: still busy
                return
        self._busy = False


def side_by_side(judge: Judge, case: Case) -> bool:
    """Whether `judge` asks a cloud model about `case`, whose calls may go side by side (a
    local model's slot takes one at a time: its calls wait for each other anyway)."""
    if isinstance(judge, RoutedJudge):
        awaits_local = judge.mode == "compare" and judge.decides == "local"
        return not case.second_opinion and not awaits_local and judge.candidate(case)
    endpoint = getattr(getattr(judge, "client", None), "endpoint", None)
    return getattr(endpoint, "backend", None) is VlmBackend.cloud


def policies_for(config: VidetteConfig, camera: str) -> list[PolicyConfig]:
    return [p for p in config.policies if p.cameras == "all" or camera in p.cameras]


def counts_as_alert(policy: PolicyConfig, verdict: Verdict) -> bool:
    if not verdict.alert or verdict.abstained:
        return False
    threshold = MIN_CONFIDENCE[policy.sensitivity]
    return verdict.confidence is None or verdict.confidence >= threshold


def early_may_alert(policy: PolicyConfig, verdict: Verdict) -> bool:
    """An early window's alert goes out now only at a level that wakes for anyone
    (`wake: always`); other levels wait for the whole clip. A policy without levels keeps
    its early alerts."""
    return not policy.levels or policy.wake_for(verdict.label) is Wake.always


def early_alert_now(policy: PolicyConfig, verdict: Verdict) -> bool:
    """Whether an early window's alert wakes now (`early_may_alert`), and the judge
    counted someone in it: with nobody in view the first seconds of a car manoeuvring
    read as a touch more often than not, nobody is getting away on foot, and the whole
    clip says whether it touched (ADR-0038). Unless it is one of the household's own
    vehicles another one brushed or hit (ADR-0041): the first seconds may be all there is
    of it."""
    if not early_may_alert(policy, verdict):
        return False
    # one of the household's vehicles brushed or hit by another (ADR-0041): at once
    return verdict.persons != 0 or verdict.household_vehicle is not None


def early_waits(policy: PolicyConfig, verdict: Verdict) -> bool:
    """Whether an early window's alert waits for the whole clip (`early_waits`, ADR-0045):
    on the test deployment four in five alerts about a car from the first seconds were
    taken back by the whole clip seconds later."""
    return verdict.label is not None and verdict.label in policy.early_waits


def held_alert(intent: dict[str, Any] | None) -> dict[str, Any] | None:
    """The early window's alert still waiting for its whole clip (`intent.held` without
    an `outcome`), if any."""
    held = (intent or {}).get(HELD)
    return held if isinstance(held, dict) and "outcome" not in held else None


def held_summary(intent: dict[str, Any]) -> str | None:
    """What the early window that waited said, for its alert."""
    for verdict in intent.get("verdicts") or []:
        if isinstance(verdict, dict) and verdict.get("alert") and verdict.get("rationale"):
            return str(verdict["rationale"])
    return None


def early_moment(intent: dict[str, Any] | None) -> FrameSet | None:
    """The early window's frames when its verdict was an alert about one of the household's
    own vehicles with nobody in view (another vehicle brushed or hit it, ADR-0041); None
    otherwise, or when its frames are gone."""
    early = intent or {}
    if early.get("phase") != "early":
        return None
    verdicts = [v for v in early.get("verdicts") or [] if isinstance(v, dict)]
    if not any(
        v.get("alert") is True and v.get("household_vehicle") and v.get("persons") == 0
        for v in verdicts
    ):
        return None
    frames = [f for f in early.get("frames") or [] if isinstance(f, dict) and f.get("path")]
    paths = [Path(str(f["path"])) for f in frames]
    if not paths or not all(p.is_file() for p in paths):
        return None
    times = [float(f["t"]) if isinstance(f.get("t"), int | float) else None for f in frames]
    return FrameSet(paths, times, "early")


def with_early_moment(
    planned: tuple[list[Sighting], list[Window], list[FrameSet]] | None,
    moment: FrameSet | None,
    chosen: FrameSet | None,
) -> tuple[list[Sighting], list[Window], list[FrameSet]] | None:
    """The whole clip judged with the early window's moment first (ADR-0041): an alert it
    shows again at a level that wakes anyone decides, with its own words and frames."""
    if moment is None:
        return planned
    if planned is None:
        if chosen is None or not chosen.paths:
            return [], [early_window(moment)], [moment]
        return [], [early_window(moment), activity_window(chosen)], [moment, chosen]
    track, windows, sets = planned
    return track, [early_window(moment), *windows], [moment, *sets]


def _quiets(record: dict[str, Any] | None) -> bool:
    """The household's quiet rule sends this alert to the digest (ADR-0037)."""
    return record is not None and not record.get("kept")


class VerdictWorker:
    def __init__(
        self,
        config: VidetteConfig,
        bus: InProcessEventBus,
        db: Database,
        *,
        emit: EmitCallback,
        backend: BackendResolver,
        judges: JudgeFactory,
        frames: FrameSource | None = None,  # FrigateClient when Frigate is configured
        media_dir: Path,
        max_age_s: float = MAX_AGE_S,
        clock: Callable[[], float] = time.time,
        people: FaceCheck | None = None,
        calibration: Calibrator | None = None,
        triage: Triager | None = None,
        slot_idle: SlotIdle | None = None,
        incidents: IncidentHint | None = None,
        alert_clip_wait_s: float = ALERT_CLIP_WAIT_S,
        early_hold_s: float = EARLY_HOLD_S,
        camera_ai: CameraAiHint | None = None,
        preferences: PreferenceMemory | None = None,
        test_mode: testmode.TestMode | None = None,
        second_look: Judge | None = None,
        presence: PresenceHint | None = None,
    ) -> None:
        self._test_mode = test_mode  # `/test`: the household counts as strangers
        self._presence = presence  # a person standing still (ADR-0051)
        self._presence_jobs: dict[str, PresenceJudging] = {}  # kept clips to judge as a stay
        self._second_look = second_look  # a stronger model's look at an alert (ADR-0042)
        self._camera_ai = camera_ai
        self._preferences = preferences
        self._triage = triage
        self._alert_clip_wait_s = alert_clip_wait_s
        self._early_hold_s = early_hold_s
        # the whole clips of alerts sent from (or waiting since) their first seconds, not
        # delivered yet
        self._alert_clips: dict[str, Incident] = {}
        self._holding: dict[str, asyncio.Task[None]] = {}  # early alerts waiting (ADR-0045)
        self._watchers: set[asyncio.Task[None]] = set()
        self._incidents = incidents
        self._slot_idle = slot_idle
        self._later_max_age_s = (
            config.understanding.triage.later_max_age_s if triage is not None else max_age_s
        )
        self._raw: dict[str, Incident] = {}  # off the bus, not looked at yet
        self._pending: dict[str, Incident] = {}  # looked at, waiting for the judge
        self._ranks: dict[str, int] = {}  # the pre-filter's order of each (triage.rules.rank)
        self._decided: dict[str, int] = {}  # set by `triage`, taken by the intake
        self._ready: asyncio.Event | None = None
        route = config.understanding.judge
        # two lanes (ADR-0036): the cloud's candidates never wait behind a local verdict
        self.lanes: tuple[Lane, ...] = (
            ("cloud", "local")
            if route.two_judges
            and route.decides != "local"
            and config.understanding.vlm.cloud is not None
            else (ONE_LANE,)
        )
        self._candidates = frozenset(route.candidates)
        self._lane: dict[str, Lane] = {}  # incident key → its lane (two lanes only)
        self._lane_ready: dict[Lane, asyncio.Event] = {}
        self._judging: set[str] = set()  # incident keys being judged now, in any lane
        self._prefiltered: dict[tuple[str, bool], tuple[float, float]] = {}  # → started, done
        if people is not None and len(self.lanes) > 1:
            people = FaceTurns(people)
        self._people = people
        self._calibration = calibration
        self._config = config
        self._bus = bus
        self._db = db
        self._emit = emit
        self._backend = backend
        self._judges = judges
        self._frames = frames
        self._media_dir = media_dir
        self._max_age_s = max_age_s
        self._clock = clock
        self._subscription: Subscription | None = None
        self._task: asyncio.Task[None] | None = None
        self._judge_cache: dict[VlmBackend, Judge] = {}
        # (incident key, early window) → when it was taken off the bus: an early window
        # and its whole clip share the key, and each keeps its own time
        self._queued: dict[tuple[str, bool], float] = {}
        self._second: dict[str, SecondOpinion] = {}  # event id → waiting for the local model
        self._second_ready: asyncio.Event | None = None
        self.status = WorkerStatus()
        self.second_backlog = 0  # clips waiting for the local model's second opinion
        self.second_working = False
        self.backlog = 0  # incidents waiting to be looked at or judged
        self.urgent = 0  # of those, not `later` (deep analysis waits for these)
        self.taken: int | None = None  # the rank `next_incident` took last

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def working(self) -> bool:
        """Judging a clip now, in any lane."""
        return bool(self._judging)

    def lane_of(self, key: str) -> Lane:
        """The lane an incident waits in: `all` with one lane; else `cloud` for a clip the
        pre-filter made a candidate, `local` for any other."""
        if len(self.lanes) == 1:
            return ONE_LANE
        return self._lane.get(key, "local")

    @property
    def has_triage(self) -> bool:
        """Whether the pre-filter looks at incidents before the judge (`triage`)."""
        return self._triage is not None

    def start(self) -> None:
        if self._task is not None:
            return
        self._subscription = self._bus.subscribe("incident.*")
        self._task = asyncio.create_task(self._run(self._subscription), name="verdicts")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if self._subscription is not None:
            self._subscription.close()
            self._subscription = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for watcher in list(self._watchers):  # also those of a worker driven by hand
            watcher.cancel()

    async def _run(self, subscription: Subscription) -> None:
        """Two loops: the intake (off the bus, through the pre-filter) and the judge."""
        self._ready = asyncio.Event()
        self._lane_ready = {lane: asyncio.Event() for lane in self.lanes}
        self._second_ready = asyncio.Event()
        if self._triage is not None:
            await self._warm()
        await self._unanswered_since_restart()
        await self._held_since_restart()
        loops = [
            asyncio.create_task(
                self._judge_loop(lane),
                name="verdicts:judge" if lane == ONE_LANE else f"verdicts:judge:{lane}",
            )
            for lane in self.lanes
        ]
        loops.append(asyncio.create_task(self._second_loop(), name="verdicts:second"))
        try:
            await self._intake_loop(subscription)
        finally:
            for loop in loops:
                loop.cancel()
            for watcher in list(self._watchers):
                watcher.cancel()
            for loop in loops:
                with contextlib.suppress(asyncio.CancelledError):
                    await loop

    async def _warm(self) -> None:
        """The usual movement per camera from the decisions of the last day."""
        assert self._triage is not None
        try:
            rows = await self._db.list_events(since_ts=self._clock() - WARM_LOOKBACK_S, limit=20000)
            learned = self._triage.warm(rows)
            self._triage.warm_fixtures(rows)
        except Exception:  # a cold memory only means fewer skips for a while
            logger.exception("pre-filter: the usual movement could not be rebuilt")
            return
        if learned:
            logger.info("pre-filter: usual movement learned from %d stored clip(s)", learned)

    async def _intake_loop(self, subscription: Subscription) -> None:
        """Newest first: a burst is looked at from its latest clip back."""
        while True:
            if not self._raw:
                self._take(self._raw, await subscription.get())
            while True:  # everything that arrived meanwhile
                try:
                    self._take(self._raw, subscription.get_nowait())
                except asyncio.QueueEmpty:
                    break
            self._count()
            # newest first, and a clip that moved before any incident-mode stretch (ADR-0038)
            key = max(
                self._raw,
                key=lambda k: (
                    not self._raw[k].stretch,
                    self._raw[k].ended_at or self._raw[k].started_at,
                ),
            )
            incident = self._raw.pop(key)
            waiting = self._pending.get(incident.key)
            if incident.partial and waiting is not None and not waiting.partial:
                continue  # the whole clip is already waiting
            klass: TriageClass | None = TriageClass.now
            if self._triage is not None:
                try:
                    klass = await self.triage(incident)
                except Exception as exc:  # a failed look never loses a clip
                    logger.exception("pre-filter failed on %s", incident.source_id)
                    await self._failed(f"pre-filter: {type(exc).__name__}: {exc}")
                    klass = TriageClass.now
            order = self._decided.pop(incident.key, None)
            if not incident.partial and await self._sent_early(incident):
                # the alert promised this clip: first of all, and never left behind
                self._watch_alert_clip(incident)
                if klass is None or klass is TriageClass.skip:
                    await self._release(incident, "the pre-filter left it out")
                else:
                    self._enqueue(incident, RANK_ALERT_CLIP)
            elif klass is not None and klass is not TriageClass.skip:
                self._enqueue(incident, rank(klass, None) if order is None else order)
            self._count()

    def _enqueue(self, incident: Incident, order: int) -> None:
        waiting = self._pending.get(incident.key)
        if incident.partial and waiting is not None and not waiting.partial:
            return
        self._pending[incident.key] = incident
        self._ranks[incident.key] = order
        self._count()
        self._wake(incident.key)

    def _wake(self, key: str) -> None:
        """Tell the lane `key` waits in (or every lane) that there is work."""
        if self._ready is not None:
            self._ready.set()
        lane = self._lane_ready.get(self.lane_of(key))
        if lane is not None:
            lane.set()

    def _wake_all(self) -> None:
        for event in self._lane_ready.values():
            event.set()

    def _count(self) -> None:
        later = sum(1 for k in self._pending if self._ranks.get(k, 0) >= RANK_LATER)
        self.backlog = len(self._raw) + len(self._pending)
        self.urgent = self.backlog - later

    async def _judge_loop(self, lane: Lane = ONE_LANE) -> None:
        """One lane's loop (the only one with one judge): the newest clip of the best rank
        waiting in it, one at a time."""
        ready = self._lane_ready.setdefault(lane, asyncio.Event())
        _LANE.set(lane)  # this task's context: the face check lets the cloud lane first
        while True:
            incident: Incident | None = None
            try:
                waiting = any(self._in_lane(k, lane) for k in self._pending)
                idle = await self._idle() if waiting else True
                ready.clear()
                incident = self.next_incident(self._pending, idle=idle, lane=lane)
                taken = self.taken
                self._count()
                if incident is None:
                    waiting = any(self._in_lane(k, lane) for k in self._pending)
                    timeout = WAIT_FOR_SLOT_S if waiting else None
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(ready.wait(), timeout=timeout)
                    continue
                self._judging.add(incident.key)
                try:
                    row = await self.handle(incident)
                finally:
                    self._judging.discard(incident.key)
                    if incident.key in self._pending:  # its whole clip waited meanwhile
                        self._wake_all()
                if row is not None and taken is not None and taken >= RANK_LATER:
                    self.status.later_judged += 1
                if incident.key in self._alert_clips:
                    await self._release(incident, "the judge gave it no verdict")
            except Exception as exc:  # the loop survives anything
                where = incident.source_id if incident is not None else "the queue"
                logger.exception("verdict worker failed on %s", where)
                await self._failed(f"{type(exc).__name__}: {exc}")
                if incident is not None and incident.key in self._alert_clips:
                    with contextlib.suppress(Exception):
                        await self._release(incident, f"the judge failed: {exc}")
                if incident is None:
                    await asyncio.sleep(WAIT_FOR_SLOT_S)

    def _in_lane(self, key: str, lane: Lane) -> bool:
        return lane == ONE_LANE or self.lane_of(key) == lane

    def _forget_marks(self, keep: int = 500) -> None:
        """Timeline marks and lanes of clips that were never judged (skipped, too old):
        dropped once there are more than `keep`."""
        if len(self._queued) + len(self._prefiltered) + len(self._lane) <= keep:
            return
        cutoff = self._clock() - 2 * max(self._max_age_s, self._later_max_age_s)
        if cutoff == -math.inf or cutoff != cutoff:  # an endless max age (tests): keep all
            return
        self._queued = {k: at for k, at in self._queued.items() if at >= cutoff}
        self._prefiltered = {k: v for k, v in self._prefiltered.items() if v[1] >= cutoff}
        live = set(self._pending) | self._judging | set(self._raw)
        self._lane = {k: lane for k, lane in self._lane.items() if k in live}

    async def _idle(self) -> bool:
        """Whether the model's slot is free for a `later` clip (always, without a gate)."""
        if self._slot_idle is None:
            return True
        backend = await self._backend()
        return backend is not VlmBackend.none and self._slot_idle(backend)

    def _best_rank(self, pending: dict[str, Incident]) -> int | None:
        if not pending:
            return None
        return min(self._ranks.get(k, 0) for k in pending)

    def _take(self, pending: dict[str, Incident], message: tuple[str, dict[str, Any]]) -> None:
        """Closed incidents and early windows (partial) wait to be judged. An early window
        never replaces the closed incident of the same clip: the whole clip says more."""
        topic, payload = message
        try:
            incident = Incident.model_validate(payload)
        except ValidationError:
            return
        if topic != "incident.closed" and not incident.partial:
            return
        waiting = pending.get(incident.key)
        if incident.partial and waiting is not None and not waiting.partial:
            return
        self._queued[(incident.key, incident.partial)] = self._clock()
        pending[incident.key] = incident

    def next_incident(
        self, pending: dict[str, Incident], *, idle: bool = True, lane: Lane = ONE_LANE
    ) -> Incident | None:
        """Drop what is too old to judge, then take the most recent incident of the best
        rank (triage.rules.rank: people, then moving vehicles, then `later`) waiting in
        `lane` (every incident with one lane). A `later` one is taken only when the model's
        slot is `idle`; it waits `later_max_age`, the others `max_age_s`. An incident whose
        event is being judged in another lane (its early window) waits for that."""
        now = self._clock()
        for key, incident in list(pending.items()):
            if key in self._alert_clips:
                continue  # first in line anyway; `alert_clip_wait_s` guards how long
            later = self._ranks.get(key, 0) >= RANK_LATER
            limit = self._later_max_age_s if later else self._max_age_s
            if now - (incident.ended_at or incident.started_at) > limit:
                del pending[key]
                self._ranks.pop(key, None)
                self._lane.pop(key, None)
                if later:
                    self.status.later_expired += 1
                else:
                    self.status.skipped_old += 1
        free = {
            k: v for k, v in pending.items() if k not in self._judging and self._in_lane(k, lane)
        }
        best = self._best_rank(free)
        self.taken = None
        if best is None or (best >= RANK_LATER and not idle):
            return None
        keys = [k for k in free if self._ranks.get(k, 0) == best]
        key = max(keys, key=lambda k: free[k].ended_at or free[k].started_at)
        self._ranks.pop(key, None)
        self._lane.pop(key, None)
        self.taken = best
        return pending.pop(key)

    def _judgeable(self, incident: Incident, row: EventRow) -> bool:
        """Whether the event still needs this verdict (see `handle`)."""
        phase = (row.intent or {}).get("phase")
        if incident.partial:
            return row.state == EventState.observed.value and phase is None
        early_alert = row.state == EventState.confirmed.value and phase == "early"
        return row.state == EventState.observed.value or early_alert

    async def triage(self, incident: Incident) -> TriageClass | None:
        """Look at one incident before it waits for the judge (vidette.triage), keep the
        decision on its event, and return its class; None when there is nothing to
        judge (no policy for the camera, too old, the event is gone or already
        decided). With the judge switched off nothing is looked at."""
        assert self._triage is not None
        if not policies_for(self._config, incident.camera):
            return None
        if await self._backend() is VlmBackend.none:
            return TriageClass.now  # `handle` leaves it observed, as without a pre-filter
        if self._clock() - (incident.ended_at or incident.started_at) > self._max_age_s:
            self.status.skipped_old += 1
            return None
        row = await self._row(incident)
        if row is None or not self._judgeable(incident, row):
            return None
        if incident.stretch and not incident.partial:
            # kept only because incident mode was on, nothing moved (ADR-0038): evidence for
            # the incident, never judged, and it takes no turn from a clip that moved
            intent = dict(row.intent or {})
            intent["triage"] = {
                "v": 1, "class": TriageClass.skip.value, "reason": "incident_stretch",
                "why": "kept for incident mode; nothing moved", "phase": "final",
            }  # fmt: skip
            await self._db.update_event(
                row.id, intent=intent, summary="not judged: kept for incident mode, nothing moved"
            )
            self._decided[incident.key] = RANK_SKIP
            return TriageClass.skip
        if incident.presence and not incident.partial:
            return await self._presence_triage(incident, row)
        case = Case(incident=incident, media=tuple(Path(m) for m in incident.media))
        looked = self._clock()
        decision, observation = await self._triage.decide(
            case, camera=incident.camera, partial=incident.partial
        )
        self._prefiltered[(incident.key, incident.partial)] = (looked, self._clock())
        self._forget_marks()
        settings = self._config.understanding.triage
        record = decision.record(
            observation,
            phase="early" if incident.partial else "final",
            weak=weak_boxes(observation, settings),
        )
        record["observed"]["persons"] = pack(observation.sightings(settings.possible_person))
        current = await self._db.get_event(row.id)  # the judge may have written since
        intent = dict((current or row).intent or {})
        previous = intent.get("triage")
        klass = decision.klass
        if not incident.partial and isinstance(previous, dict) and previous.get("phase") == "early":
            record["early"] = {k: previous[k] for k in ("class", "why", "reason") if k in previous}
            if previous.get("class") == TriageClass.now.value and klass is not TriageClass.now:
                # someone was in its first seconds: the whole clip is judged like them
                klass = TriageClass.now
                record.update(
                    {"class": klass.value, "why": f"early window: {previous.get('why')}",
                     "reason": "early_" + str(previous.get("reason") or "now")}
                )  # fmt: skip
        camera_ai = await self._camera_evidence(incident)
        if camera_ai is not None:
            intent["camera_ai"] = camera_ai
            hint = self._camera_ai
            rule = None
            if hint is not None and hint.uses(incident.camera):
                rule = camera_rule(
                    camera_ai, decision.facts.person, animal_max_person=hint.animal_max_person
                )
            if rule is not None and rule.klass != klass.value:
                # the camera's own detector (ADR-0024): a person it saw is judged first;
                # an animal and nobody, by both detectors, is not judged
                record["camera"] = {"class": klass.value, "why": record.get("why")}
                klass = TriageClass(rule.klass)
                record.update({"class": klass.value, "why": rule.why, "reason": rule.reason})
        summary = None
        if klass is TriageClass.skip and not incident.partial and not intent.get("verdicts"):
            summary = f"not judged: {decision.why}"
        if (
            klass is not TriageClass.now
            and not incident.partial
            and self._incident_at(incident.started_at)
        ):
            # incident mode (ADR-0022): nothing from these minutes is skipped or left to
            # an idle slot; judged right after the clips with people
            record["incident"] = {"class": klass.value, "why": record.get("why")}
            klass = TriageClass.now
            record.update({"class": klass.value, "why": "incident mode", "reason": "incident"})
            summary = None
        intent["triage"] = record
        self._decided[incident.key] = rank(klass, str(record.get("reason")))
        if len(self.lanes) > 1:  # the cloud judges a candidate first: it never waits behind
            self._lane[incident.key] = (  # a clip the local model judges (ADR-0036)
                "cloud" if is_candidate(record, self._candidates) else "local"
            )
        await self._db.update_event(row.id, intent=intent, summary=summary)
        logger.info(
            "pre-filter %s %s%s: %s (%s) in %.1f s",
            row.id, incident.camera, " early" if incident.partial else "",
            klass.value, record["why"], observation.seconds,
        )  # fmt: skip
        sightings = observation.sightings(settings.possible_person)
        self._watch_presence(incident, decision.facts, sightings)
        return klass

    def _watch_presence(
        self, incident: Incident, facts: Facts, sightings: Sequence[Sighting]
    ) -> None:
        """A finished clip with a person (not only a shape that is always there) on a
        camera the presence watch looks at starts a watch there (ADR-0051)."""
        presence = self._presence
        settings = self._config.understanding.triage
        if presence is None or incident.partial or incident.stretch or facts.fixture:
            return
        if facts.person < settings.possible_person or not sightings:
            return
        try:
            if presence.watches(incident.camera) and presence.seen(incident, sightings):
                logger.info("presence watch on %s after %s", incident.camera, incident.source_id)
        except Exception:  # a watch never stands in the way of a verdict
            logger.exception("presence watch on %s not started", incident.camera)

    async def _presence_triage(self, incident: Incident, row: EventRow) -> TriageClass:
        """A stretch kept while a person stood still (ADR-0051): the one clip of the stay
        the presence watch says to judge goes first, as a clip with a person; any other is
        evidence, never judged on its own. Either way it is a person event of the camera,
        so the whole stay (vidette.linked) runs through it."""
        judging: PresenceJudging | None = None
        evidence: dict[str, Any] | None = None
        if self._presence is not None:
            try:
                judging = self._presence.judging(incident)
                evidence = None if judging is not None else self._presence.evidence(incident)
            except Exception:  # never in the way: kept as evidence
                logger.exception("presence judging of %s failed", row.id)
        intent = dict(row.intent or {})
        timeline = dict(intent.get("timeline") or {})
        timeline.setdefault("person_seen", round(incident.started_at, 3))
        intent["timeline"] = timeline
        if judging is None:
            if evidence is not None:
                intent["presence"] = evidence
            intent["triage"] = {
                "v": 1, "class": TriageClass.skip.value, "reason": "presence_stretch",
                "why": "kept while a person stood still; judged as part of the stay",
                "phase": "final",
            }  # fmt: skip
            await self._db.update_event(
                row.id, intent=intent,
                summary="not judged on its own: kept while a person stood still",
            )  # fmt: skip
            self._decided[incident.key] = RANK_SKIP
            return TriageClass.skip
        intent["presence"] = judging.record
        record: dict[str, Any] = {
            "v": 1, "class": TriageClass.now.value, "reason": "person",
            "why": f"a person stood still about {judging.record.get('minutes')} min "
            "(presence watch)",
            "phase": "final", "presence": judging.stay,
        }  # fmt: skip
        intent["triage"] = record
        self._presence_jobs[incident.key] = judging
        self._decided[incident.key] = rank(TriageClass.now, "person")
        if len(self.lanes) > 1:
            self._lane[incident.key] = (
                "cloud" if is_candidate(record, self._candidates) else "local"
            )
        await self._db.update_event(row.id, intent=intent)
        logger.info("pre-filter %s %s: now (%s)", row.id, incident.camera, record["why"])
        return TriageClass.now

    async def _camera_evidence(self, incident: Incident) -> dict[str, Any] | None:
        """What the camera's own detector said during the clip; None without one. Never
        in the way of a verdict."""
        if self._camera_ai is None:
            return None
        try:
            return await self._camera_ai.evidence(
                incident.camera, incident.started_at, incident.ended_at
            )
        except Exception as exc:
            logger.info("camera AI evidence for %s: %s", incident.camera, exc)
            return None

    async def _sent_early(self, incident: Incident) -> bool:
        """Whether this whole clip belongs to an alert already sent from its first
        seconds (the event is confirmed with an early verdict), or to one that waits for
        it (`intent.held`, ADR-0045)."""
        if incident.key in self._alert_clips:
            return True
        try:
            row = await self._db.get_event_by_source(incident.source, incident.source_id)
        except Exception:  # a hint, never in the way
            logger.exception("could not look up %s", incident.source_id)
            return False
        if row is None or (row.intent or {}).get("phase") != "early":
            return False
        if row.state == EventState.observed.value:
            return held_alert(row.intent) is not None
        return row.state == EventState.confirmed.value

    def _hold(self, incident: Incident) -> None:
        """An early alert waits for its whole clip (ADR-0045); while the clip is still
        being recorded `early_hold_s` later, it goes out as it is."""
        waiting = self._holding.pop(incident.key, None)
        if waiting is not None:
            waiting.cancel()
        task = asyncio.create_task(self._hold_deadline(incident), name="verdicts:early-hold")
        self._holding[incident.key] = task
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)

    async def _hold_deadline(self, incident: Incident) -> None:
        await asyncio.sleep(self._early_hold_s)
        if self._holding.get(incident.key) is asyncio.current_task():
            del self._holding[incident.key]
        if incident.key in self._alert_clips:
            return  # the whole clip is in: `alert_clip_wait_s` guards it from here
        try:
            await self._send_held(
                incident, f"still recording {self._early_hold_s:.0f} s after its first seconds"
            )
        except Exception:  # never lost silently: the log says why
            logger.exception("early alert of %s not sent", incident.source_id)

    async def _send_held(self, incident: Incident, why: str) -> None:
        """The early alert that waited goes out as an early alert (its whole clip will
        complete it, as for any early alert): the recording goes on."""
        row = await self._row(incident)
        if row is None or row.state != EventState.observed.value:
            return
        intent = dict(row.intent or {})
        held = held_alert(intent)
        if held is None or intent.get("phase") != "early":
            return
        logger.warning("early alert %s %s goes out: %s", row.id, row.camera, why)
        intent[HELD] = {**held, "outcome": "sent early", "why": why[:200]}
        self.status.confirmed += 1
        await self._settle(
            row.id, EventState.confirmed, held_summary(intent), intent,
            str(held.get("policy") or "") or None, "event.confirmed",
        )  # fmt: skip

    def _watch_alert_clip(self, incident: Incident) -> None:
        """Release the whole clip as it is when the judge has not delivered it within
        `alert_clip_wait_s` (busy with other clips, or slow)."""
        waiting = self._holding.pop(incident.key, None)
        if waiting is not None:  # the clip is in: no longer "still recording"
            waiting.cancel()
        self._alert_clips[incident.key] = incident
        task = asyncio.create_task(self._deadline(incident), name="verdicts:alert-clip")
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)

    async def _deadline(self, incident: Incident) -> None:
        await asyncio.sleep(self._alert_clip_wait_s)
        if incident.key not in self._alert_clips:
            return
        waited = "still waiting" if incident.key in self._pending else "still being judged"
        try:
            await self._release(
                incident, f"no verdict within {self._alert_clip_wait_s:.0f} s ({waited})"
            )
        except Exception:  # never lost silently: the log says why
            logger.exception("whole clip of %s not released", incident.source_id)

    async def _release(self, incident: Incident, why: str) -> None:
        """Hand an early alert's whole clip to the bot without a verdict for it: the early
        verdict stands, `intent.final.why` says why, `event.updated` makes the bot attach
        the clip. A verdict that comes later (the judge still busy with it) edits the
        alert again. Nothing for an event that is no longer an early alert."""
        if self._alert_clips.pop(incident.key, None) is None:
            return
        if self._pending.pop(incident.key, None) is not None:
            self._ranks.pop(incident.key, None)
            self._lane.pop(incident.key, None)
            self._count()
        row = await self._row(incident)
        if row is None:
            logger.warning("whole clip of %s: its event is gone", incident.source_id)
            return
        intent = dict(row.intent or {})
        held = held_alert(intent)
        if row.state == EventState.observed.value and held is not None:
            # an early alert that waited for this clip (ADR-0045): it goes out now
            logger.warning(
                "alert %s %s: the early alert goes out without the whole clip's verdict: %s",
                row.id, row.camera, why,
            )  # fmt: skip
            intent[HELD] = {**held, "outcome": "released", "why": why[:200]}
            intent["phase"] = "final"
            intent["final"] = {"verdicts": [], "why": why[:200], HELD: intent[HELD]}
            self.status.released += 1
            self.status.confirmed += 1
            await self._settle(
                row.id, EventState.confirmed, held_summary(intent), intent,
                str(held.get("policy") or "") or None, "event.confirmed",
            )  # fmt: skip
            return
        if row.state != EventState.confirmed.value or intent.get("phase") != "early":
            return  # the judge has delivered it meanwhile
        logger.warning(
            "alert %s %s: the whole clip goes without its own verdict: %s",
            row.id, row.camera, why,
        )  # fmt: skip
        intent["phase"] = "final"
        intent["final"] = {"verdicts": [], "why": why[:200]}
        self.status.released += 1
        await self._settle(
            row.id, EventState.confirmed, row.summary, intent, row.policy, "event.updated"
        )

    def _others_waiting(self) -> bool:
        """Clips judged now (people, moving vehicles) wait behind this one."""
        return any(self._ranks.get(k, 0) < RANK_LATER for k in self._pending)

    def _incident_at(self, at: float) -> bool:
        if self._incidents is None:
            return False
        try:
            return self._incidents.active(at) is not None
        except Exception:  # a hint, never in the way
            logger.exception("incident mode could not be read")
            return False

    async def _failed(self, error: str) -> None:
        self.status.failed += 1
        self.status.last_error = error[:300]
        if self.status.failed == 1 or self.status.failed % _FAILURE_EMIT_EVERY == 0:
            with contextlib.suppress(Exception):
                await self._emit(
                    "verdict.failed", {"error": error[:300], "count": self.status.failed}
                )

    def _judge(self, backend: VlmBackend) -> Judge:
        if backend not in self._judge_cache:
            self._judge_cache[backend] = self._judges(backend)
        return self._judge_cache[backend]

    async def _row(self, incident: Incident) -> EventRow | None:
        for delay in (0.0, *_ROW_WAIT_S):
            if delay:
                await asyncio.sleep(delay)
            row = await self._db.get_event_by_source(incident.source, incident.source_id)
            if row is not None:
                return row
        return None

    def _staged(self, incident: Incident, row: EventRow) -> dict[str, Any] | None:
        """`intent.test_mode` when the event started during a test (`/test`), or its early
        window was judged as one; None otherwise."""
        window = self._test_mode.covering(incident.started_at) if self._test_mode else None
        if window is not None:
            return window.record()
        kept = testmode.record(row.intent)
        return dict(kept) if kept is not None else None

    async def _case(self, incident: Incident, row: EventRow, frames: int) -> Case:
        if incident.media:
            return Case(incident=incident, media=tuple(Path(m) for m in incident.media))
        if self._frames is not None:
            fetched = await self._frames.incident_frames(incident, count=frames)
            if fetched:
                folder = self._media_dir / "verdict-frames" / row.id
                folder.mkdir(parents=True, exist_ok=True)
                paths = []
                for index, frame in enumerate(fetched, start=1):
                    path = folder / f"{index}.jpg"
                    await asyncio.to_thread(path.write_bytes, frame.jpeg)
                    paths.append(path)
                return Case(incident=incident, media=tuple(paths))
        if row.snapshot_path is not None:
            return Case(incident=incident, media=(Path(row.snapshot_path),))
        return Case(incident=incident)

    async def _choose_frames(self, case: Case, event_id: str, count: int) -> FrameSet | None:
        """The frames every policy is judged on, chosen once from the clip (where the
        picture changed, vidette.verdicts.frames) and kept under
        `media_dir/judge-frames/<event id>/` for the alert's album. None without a clip,
        or when the clip cannot be read (each judge then uses what is on disk)."""
        if first_video(case) is None:
            return None
        out_dir = self._media_dir / "judge-frames" / event_id
        try:
            return await frame_set(case, count, work_dir=out_dir, out_dir=out_dir)
        except (MediaToolError, OSError) as exc:
            logger.info("frames for %s not chosen from the clip: %s", event_id, exc)
            return None

    async def _presence_frames(
        self, case: Case, event_id: str, judging: PresenceJudging, count: int
    ) -> FrameSet | None:
        """A stay's kept clip (ADR-0051): frames spread over it, enlarged on where the
        person stood; None when the clip cannot be read (the usual frames then)."""
        video = first_video(case)
        if video is None:
            return None
        out_dir = self._media_dir / "judge-frames" / event_id
        try:
            return await presence_frames(
                video, judging, out_dir, count=count,
                duration_s=case.incident.duration_s or 0.0,
            )  # fmt: skip
        except (MediaToolError, OSError) as exc:
            logger.info("presence frames for %s not extracted: %s", event_id, exc)
            return None

    async def handle(self, incident: Incident) -> EventRow | None:
        """Judge one incident; returns the updated row, or None when skipped.

        An early window (`incident.partial`) is judged once, while the event is still
        observed: an alert confirms the event at once (the bot sends it), anything else
        leaves it observed and changes nothing. The closed incident of the same clip is
        then judged whole, also after an early alert: its verdict replaces the early one
        (`event.updated` when the event stays confirmed, `event.dismissed` when the whole
        clip is not an alert), so an early "nothing" never hides a later alert, and an
        early alert is corrected or completed by the clip."""
        policies = policies_for(self._config, incident.camera)
        if not policies:
            return None
        backend = await self._backend()
        if backend is VlmBackend.none:
            return None
        ended = incident.ended_at or incident.started_at
        if self._clock() - ended > self._max_age_s:
            self.status.skipped_old += 1
            return None
        row = await self._row(incident)
        if row is None:
            return None
        phase = (row.intent or {}).get("phase")
        early_alert = row.state == EventState.confirmed.value and phase == "early"
        if incident.partial:
            if row.state != EventState.observed.value or phase is not None:
                return None
        elif row.state != EventState.observed.value and not early_alert:
            return None

        started = self._clock()
        judge = self._judge(backend)
        frames = self._config.understanding.vlm.frames_per_call
        staged = self._staged(incident, row)
        case = await self._case(incident, row, frames)
        triage = (row.intent or {}).get("triage")
        if isinstance(triage, dict):  # which judge a routed clip goes to (ADR-0026)
            case = replace(case, triage=triage)
        if self._incidents is not None:
            with contextlib.suppress(Exception):  # a hint for the judge, never in the way
                case = replace(
                    case, context=self._incidents.context(incident.camera, incident.started_at)
                )
        presence = (
            self._presence_jobs.pop(incident.key, None)
            if incident.presence and not incident.partial
            else None
        )
        if presence is not None:  # a person standing still (ADR-0051): how long, said first
            case = replace(case, context=" ".join(c for c in (presence.context, case.context) if c))
        if self._preferences is not None and self._preferences.enabled:
            try:  # the household's examples (ADR-0033): a hint, never in the way
                case = replace(
                    case, preferences=await self._preferences.for_camera(incident.camera)
                )
            except Exception as exc:
                logger.warning("preferences unavailable for %s: %s", row.id, exc)
        chosen = None
        if presence is not None:
            chosen = await self._presence_frames(case, row.id, presence, frames)
        if chosen is None:
            chosen = await self._choose_frames(
                case, f"{row.id}/early" if incident.partial else row.id, frames
            )
        if chosen is not None:
            case = replace(case, frames=chosen)
        # the person's track first: the windows are judged around it, and the face check
        # puts each face on its person with it (ADR-0034); a stay's clip is one call
        planned = (
            None
            if incident.partial or presence is not None
            else await self._windows(case, chosen, row)
        )
        people: dict[str, Any] | None = None
        report: PeopleReport | None = None
        if self._people is not None:
            try:
                report = await self._people.check(
                    case,
                    crop_writer(self._media_dir, f"faces/{row.id}"),
                    persons=self._persons(case, row, planned),
                )
            except Exception as exc:  # a face check never blocks the verdict
                logger.warning("face check failed on %s: %s", row.id, exc)
                people = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            else:
                case = replace(case, people=report)
                people = report.model_dump(mode="json")
        if staged is not None:  # test mode: the household counts as strangers
            case = replace(case, household_unknown=True)
            if report is not None:
                case = replace(case, people=testmode.household_unknown(report))
        judged_case = case  # what every judge is given (a second opinion too)
        if not incident.partial:  # the early window's moment at our car, judged again
            planned = with_early_moment(planned, early_moment(row.intent), chosen)
        windowed: dict[str, Any] | None = None
        results: list[tuple[PolicyConfig, Verdict]] = []
        prepared = self._clock()
        for policy in policies:
            if planned is None:
                text = policy_text(policy, test_mode=case.household_unknown)
                verdict = await judge.judge(case, text)
            else:
                verdict, shown, windowed = await self._judge_windows(judge, case, policy, planned)
                chosen = shown
                case = replace(case, frames=shown)
            if not incident.partial and counts_as_alert(policy, verdict):
                verdict = await self.second_look(case, policy, verdict)
            results.append((policy, verdict))
        answered = self._clock()

        alerting = [(p, v) for p, v in results if counts_as_alert(p, v)]
        decided = [(p, v) for p, v in results if not v.abstained]
        intent: dict[str, Any] = {
            "judge": getattr(judge, "name", "judge"),
            "backend": backend.value,
            "phase": "early" if incident.partial else "final",
            "verdicts": [verdict_record(policy, verdict) for policy, verdict in results],
        }
        previous = row.intent or {}
        if phase == "early":
            intent["early"] = {
                key: previous[key] for key in ("verdicts", "frames", "stream") if key in previous
            }
        if people is not None:
            intent["people"] = people
        elif "people" in previous:
            intent["people"] = previous["people"]
        if windowed is not None:
            intent["windows"] = windowed
        if presence is not None:
            intent["presence"] = presence.record
        if staged is not None:
            intent[testmode.KEY] = staged
        if self._triage is None:  # with the pre-filter, it kept the evidence already
            camera_ai = await self._camera_evidence(incident)
            if camera_ai is not None:
                intent["camera_ai"] = camera_ai
        if chosen is not None:
            intent["frames"] = [{"path": str(path), "t": at} for path, at in chosen.timed()]
            if chosen.health is not None:
                intent["stream"] = {
                    **chosen.health.model_dump(mode="json"),
                    "interrupted": chosen.health.interrupted,
                }
        album_dir = (
            self._media_dir / "judge-frames" / (f"{row.id}/early" if incident.partial else row.id)
        )
        leading = alerting or decided
        album = await album_frames(
            case, chosen, leading[0][1] if leading else None, report, album_dir
        )
        if album:
            intent["album"] = album
        intent["timeline"] = self._timeline(
            previous, incident, started, results, prepared=prepared, answered=answered
        )
        self.status.judged += 1
        self.status.last_judged_at = self._clock()
        concluded = await self._conclude(
            incident, row, results, intent, previous, early_alert=early_alert
        )
        if not incident.partial and any(pending_local(v) for _p, v in results):
            self._ask_second(
                SecondOpinion(
                    row.id, incident, judged_case, planned, results, backend,
                    alert=concluded is not None and concluded.state == EventState.confirmed.value,
                )
            )  # fmt: skip
        return concluded

    async def _conclude(
        self,
        incident: Incident,
        row: EventRow,
        results: list[tuple[PolicyConfig, Verdict]],
        intent: dict[str, Any],
        previous: dict[str, Any],
        *,
        early_alert: bool,
    ) -> EventRow | None:
        """The event's state from its verdicts (see `handle`)."""
        alerting = [(p, v) for p, v in results if counts_as_alert(p, v)]
        decided = [(p, v) for p, v in results if not v.abstained]
        if incident.partial:
            # the first seconds alert only for levels that wake for anyone (ADR-0017): a
            # person who seems to stop in 8 s mostly walks on, and the whole clip says so;
            # only the household, for sure, never (ADR-0037); nobody counted, never
            # (ADR-0038): the whole clip decides
            alerting = [
                (p, v)
                for p, v in alerting
                if early_alert_now(p, v) and not _quiets(self._household(intent, p, v))
            ]
            if alerting and await self._calibrated(*alerting[0], incident.camera):
                alerting = []  # a calibration step keeps it out of the alerts for now
            now = [(p, v) for p, v in alerting if not early_waits(p, v)]
            if alerting and not now:  # it waits for the whole clip, never longer (ADR-0045)
                policy, verdict = alerting[0]
                intent[HELD] = {"policy": policy.name, "scenario": verdict.label,
                                "at": round(self._clock(), 3)}  # fmt: skip
                await self._db.update_event(row.id, intent=await self._fresh(row.id, intent))
                self.status.held += 1
                self._hold(incident)
                logger.info(
                    "early alert %s %s (%s) waits for the whole clip",
                    row.id, incident.camera, verdict.label,
                )  # fmt: skip
                return await self._db.get_event(row.id)
            if not now:  # nothing yet: the whole clip decides
                await self._db.update_event(row.id, intent=await self._fresh(row.id, intent))
                return await self._db.get_event(row.id)
            policy, verdict = now[0]
            self.status.confirmed += 1
            return await self._settle(
                row.id, EventState.confirmed, verdict.rationale, intent, policy.name,
                "event.confirmed",
            )  # fmt: skip
        held = held_alert(previous)
        if held is not None:  # the early alert that waited: how the whole clip settled it
            outcome = "alert" if alerting else "dismissed" if decided else "no verdict"
            intent.setdefault("early", {})[HELD] = {**held, "outcome": outcome}
        if alerting:
            self.status.confirmed += 1
            if early_alert:  # it woke already: the clip's verdict completes that alert
                policy, verdict = alerting[0]
            else:
                policy, verdict = await self._who_wakes(intent, alerting, row)
            topic = "event.updated" if early_alert else "event.confirmed"
            return await self._settle(
                row.id, EventState.confirmed, verdict.rationale, intent, policy.name, topic
            )
        if decided:
            policy, verdict = decided[0]
            self.status.dismissed += 1
            if held is not None:
                self.status.held_dropped += 1
            return await self._settle(
                row.id, EventState.dismissed, verdict.rationale, intent, None, "event.dismissed"
            )
        if held is not None:  # the clip got no verdict: what the first seconds saw goes out
            self.status.confirmed += 1
            kept = dict(previous)
            kept.pop(HELD, None)
            kept["timeline"] = intent["timeline"]
            kept["phase"] = "final"
            kept["final"] = {"verdicts": intent["verdicts"], HELD: intent["early"][HELD]}
            return await self._settle(
                row.id, EventState.confirmed, held_summary(previous), kept,
                str(held.get("policy") or row.policy or "") or None, "event.confirmed",
            )  # fmt: skip
        if early_alert:  # the clip got no verdict: the early one stands, with the clip
            kept = dict(previous)
            kept["timeline"] = intent["timeline"]
            kept["phase"] = "final"
            kept["final"] = {"verdicts": intent["verdicts"]}
            return await self._settle(
                row.id, EventState.confirmed, row.summary, kept, row.policy, "event.updated"
            )
        reasons = "; ".join(sorted({v.rationale or "no reason" for _p, v in results}))
        await self._db.update_event(
            row.id, summary=f"no verdict: {reasons}", intent=await self._fresh(row.id, intent)
        )
        self.status.undecided += 1
        return await self._db.get_event(row.id)

    # --- the second opinion (ADR-0027) -----------------------------------------------------

    def _ask_second(self, job: SecondOpinion) -> None:
        self._second[job.event_id] = job
        self.second_backlog = len(self._second)
        if self._second_ready is not None:
            self._second_ready.set()

    async def _second_loop(self) -> None:
        assert self._second_ready is not None
        while True:
            if not self._second:
                self._second_ready.clear()
                await self._second_ready.wait()
                continue
            job = await self._next_second()
            if job is None:
                continue
            self.second_working = True
            try:
                await self.second_opinion(job)
            except Exception as exc:  # the loop survives anything
                logger.exception("second opinion failed on %s", job.event_id)
                await self._failed(f"second opinion: {type(exc).__name__}: {exc}")
                with contextlib.suppress(Exception):
                    await self._no_second(job, "failed")
            finally:
                self.second_working = False

    async def _next_second(self) -> SecondOpinion | None:
        """Drop what is too old to matter, then the alerts first (their message waits for
        the line), then the newest clip."""
        now = self._clock()
        for key, job in list(self._second.items()):
            if now - (job.incident.ended_at or job.incident.started_at) > self._max_age_s:
                del self._second[key]
                await self._no_second(job, "too_late")
        self.second_backlog = len(self._second)
        if not self._second:
            return None
        key = max(
            self._second,
            key=lambda k: (
                self._second[k].alert,
                self._second[k].incident.ended_at or self._second[k].incident.started_at,
            ),
        )
        job = self._second.pop(key)
        self.second_backlog = len(self._second)
        return job

    async def drain_second_opinions(self) -> int:
        """Every waiting second opinion, now (`vidette eval alerts` replays: no loop runs
        there). Returns how many were given."""
        given = 0
        while self._second:
            job = await self._next_second()
            if job is not None:
                await self.second_opinion(job)
                given += 1
        return given

    async def second_opinion(self, job: SecondOpinion) -> EventRow | None:
        """Ask the local model about the clip it has not judged yet, with the same frames
        and windows; weigh its verdict with the first (`decides`) and settle the event."""
        judge = self._judge(job.backend)
        decides = self._config.understanding.judge.decides
        started = self._clock()
        results: list[tuple[PolicyConfig, Verdict]] = []
        case = replace(job.case, second_opinion=True)
        for policy, first in job.results:
            if not pending_local(first):
                results.append((policy, first))
                continue
            text = policy_text(policy, test_mode=case.household_unknown)
            if job.planned is None:
                second = await judge.judge(case, text)
            else:
                second, _shown, _windowed = await self._judge_windows(
                    judge, case, policy, job.planned
                )
            if decides == "either":  # an alert from either: the late one may wake
                results.append((policy, arbitrate(first, second, decides, text)))
            else:  # the first verdict stands; the second is kept for scoring only
                results.append((policy, first_stands(first, second, text)))
        row = await self._db.get_event(job.event_id)
        if row is None:
            return None
        intent = dict(row.intent or {})
        intent["verdicts"] = [verdict_record(policy, verdict) for policy, verdict in results]
        timeline = dict(intent.get("timeline") or {})
        timeline["second_started"] = round(started, 3)
        timeline["second_finished"] = round(self._clock(), 3)
        intent["timeline"] = timeline
        self.status.second_given += 1
        alerting = [(p, v) for p, v in results if counts_as_alert(p, v)]
        decided = [(p, v) for p, v in results if not v.abstained]
        logger.info(
            "second opinion on %s %s: %s", row.id, row.camera,
            "; ".join(f"{p.name}: {v.route}" for p, v in results),
        )  # fmt: skip
        if row.state == EventState.confirmed.value:
            policy_name, summary = row.policy, row.summary
            if alerting:
                policy_name, summary = alerting[0][0].name, alerting[0][1].rationale
            return await self._settle(
                row.id, EventState.confirmed, summary, intent, policy_name, "event.updated",
                second_opinion=True,
            )  # fmt: skip
        if alerting:  # the first judge said no or could not tell: a late alert
            policy, verdict = await self._who_wakes(intent, alerting, row)
            self.status.confirmed += 1
            self.status.second_alerts += 1
            return await self._settle(
                row.id, EventState.confirmed, verdict.rationale, intent, policy.name,
                "event.confirmed",
            )  # fmt: skip
        if row.state == EventState.observed.value and decided:
            self.status.dismissed += 1
            return await self._settle(
                row.id, EventState.dismissed, decided[0][1].rationale, intent, None,
                "event.dismissed",
            )  # fmt: skip
        await self._db.update_event(row.id, intent=await self._fresh(row.id, intent))
        return await self._db.get_event(row.id)

    async def _no_second(self, job: SecondOpinion, why: str) -> None:
        """The local model never gave its opinion: kept as "no answer", and an alert that
        said it was still thinking is edited."""
        self.status.second_missed += 1
        row = await self._db.get_event(job.event_id)
        if row is None:
            return
        logger.info("second opinion on %s: none (%s)", row.id, why)
        intent = dict(row.intent or {})
        if not _unpend(intent, why):
            return
        if row.state == EventState.confirmed.value:
            await self._settle(
                row.id, EventState.confirmed, row.summary, intent, row.policy, "event.updated",
                second_opinion=True,
            )  # fmt: skip
        else:
            await self._db.update_event(row.id, intent=await self._fresh(row.id, intent))

    async def _unanswered_since_restart(self) -> None:
        """Second opinions lost with the last run: "no answer", so no alert keeps saying
        the local model is still thinking."""
        try:
            rows = await self._db.list_events(
                since_ts=self._clock() - UNANSWERED_LOOKBACK_S, limit=5000
            )
        except Exception:  # a hint, never in the way
            logger.exception("could not look for second opinions lost with the last run")
            return
        for row in rows:
            intent = dict(row.intent or {})
            if not _unpend(intent, "restart"):
                continue
            self.status.second_missed += 1
            with contextlib.suppress(Exception):
                if row.state == EventState.confirmed.value:
                    await self._settle(
                        row.id, EventState.confirmed, row.summary, intent, row.policy,
                        "event.updated", second_opinion=True,
                    )  # fmt: skip
                else:
                    await self._db.update_event(row.id, intent=intent)

    async def _held_since_restart(self) -> None:
        """Early alerts that were waiting for their whole clip when the last run ended
        (ADR-0045) go out as they are: the clip they waited for may be lost with it."""
        try:
            rows = await self._db.list_events(since_ts=self._clock() - self._max_age_s, limit=500)
        except Exception:  # a hint, never in the way
            logger.exception("could not look for early alerts left waiting by the last run")
            return
        for row in rows:
            if row.state != EventState.observed.value or held_alert(row.intent) is None:
                continue
            if (row.intent or {}).get("phase") != "early" or not row.source or not row.source_ref:
                continue
            incident = Incident(
                source=row.source, source_id=row.source_ref,
                camera=row.camera, started_at=row.started_at, ended_at=row.ended_at,
            )  # fmt: skip
            with contextlib.suppress(Exception):
                await self._send_held(incident, "the service restarted while it waited")

    def _persons(
        self,
        case: Case,
        row: EventRow,
        planned: tuple[list[Sighting], list[Window], list[FrameSet]] | None,
    ) -> PersonSource | None:
        """Where the person detector saw people in the clip, for the face check: the
        track the windows were planned on, else one made when the check asks (it asks
        only when there are faces in two frames or more), else what the pre-filter kept.
        None without any of them."""
        if planned is not None:
            track = planned[0]

            async def planned_track() -> list[Sighting]:
                return track

            return planned_track
        stored = stored_sightings(row.intent)
        detector = self._triage.detector if self._triage is not None else None
        video = first_video(case)
        if detector is None or video is None:
            if not stored:
                return None

            async def kept() -> list[Sighting]:
                return stored

            return kept
        every = self._config.understanding.windows.seconds("track_every")

        async def made() -> list[Sighting]:
            try:
                return await person_track(video, detector, every_s=every, work_dir=self._media_dir)
            except (MediaToolError, OSError) as exc:
                logger.info("no person track for the faces of %s: %s", row.id, exc)
                return stored

        return made

    async def second_look(self, case: Case, policy: PolicyConfig, verdict: Verdict) -> Verdict:
        """A stronger model looks at the whole clip again before an alert goes out
        (ADR-0042, `understanding.judge.second_look`): frames where the picture changed,
        the same policy. Its sure "not an alert" stops the alert; its alert lends the
        alert its words. No answer, an unsure one or a failure: the alert as it was."""
        settings = self._config.understanding.judge.second_look
        video = first_video(case)
        if self._second_look is None or settings is None or video is None:
            return verdict
        try:
            frames = await frame_set(
                Case(incident=case.incident, media=(video,)), settings.frames,
                work_dir=self._media_dir / "second-look",
            )  # fmt: skip
            text = policy_text(policy, test_mode=case.household_unknown)
            other = await self._second_look.judge(replace(case, frames=frames), text)
        except Exception as exc:  # never in the way of an alert
            logger.warning("second look at %s failed: %s", case.incident.source_id, exc)
            return verdict
        alert = counts_as_alert(policy, other)
        look: dict[str, Any] = {
            "model": other.model, "label": other.label, "level": other.level, "alert": alert,
            "confidence": other.confidence, "rationale": other.rationale,
            "frames": len(frames.paths),
        }  # fmt: skip
        spent: dict[str, Any] = {
            "vlm_calls": verdict.vlm_calls + other.vlm_calls,
            "images_sent": verdict.images_sent + other.images_sent,
            "cost_usd": None
            if verdict.cost_usd is None and other.cost_usd is None
            else (verdict.cost_usd or 0.0) + (other.cost_usd or 0.0),
        }
        if other.error is not None or other.abstained:
            return verdict.model_copy(update={"second_look": look, **spent})
        if not alert and other.confidence is not None and other.confidence >= settings.veto_at:
            logger.info(
                "second look stopped the alert %s (%s): %s %.2f",
                case.incident.source_id, verdict.label, other.label, other.confidence,
            )  # fmt: skip
            return verdict.model_copy(
                update={
                    "alert": False, "label": other.label, "level": other.level,
                    "confidence": other.confidence, "rationale": other.rationale,
                    "second_look": {**look, "vetoed": verdict.label}, **spent,
                }
            )  # fmt: skip
        if alert and other.rationale:  # the stronger model's words for what it saw
            return verdict.model_copy(
                update={"rationale": other.rationale, "second_look": look, **spent}
            )
        return verdict.model_copy(update={"second_look": look, **spent})

    async def _windows(
        self, case: Case, chosen: FrameSet | None, row: EventRow
    ) -> tuple[list[Sighting], list[Window], list[FrameSet]] | None:
        """A long clip with a person in it: the person's track and the windows around
        them, with their frames on disk (vidette.verdicts.windows); None for any other
        clip, and whenever the track could not be made (the frames chosen as usual are
        judged then)."""
        settings = self._config.understanding.windows
        detector = self._triage.detector if self._triage is not None else None
        video = first_video(case)
        duration = chosen.duration_s if chosen is not None else None
        if not settings.enabled or detector is None or video is None or duration is None:
            return None
        if duration <= settings.seconds("long_clip"):
            return None
        triage = (row.intent or {}).get("triage")
        facts = triage.get("facts") if isinstance(triage, dict) else None
        person = facts.get("person") if isinstance(facts, dict) else None
        threshold = self._config.understanding.triage.possible_person
        if not isinstance(person, int | float) or person < threshold:
            return None  # nobody seen by the pre-filter: no person to centre on
        try:
            track = await person_track(
                video, detector, every_s=settings.seconds("track_every"),
                work_dir=self._media_dir,
            )  # fmt: skip
        except (MediaToolError, OSError) as exc:
            logger.info("no person track for %s: %s", row.id, exc)
            return None
        frames = self._config.understanding.vlm.frames_per_call
        health = chosen.health if chosen is not None else None
        windows = plan(
            track, frames=frames, window_s=settings.seconds("window"),
            max_windows=settings.max_windows,
            gaps=[(a, b) for a, b in health.gaps] if health is not None else None,
        )  # fmt: skip
        if not windows:
            return None
        real = real_times(track, [(a, b) for a, b in health.gaps] if health is not None else [])
        seen = (min(s.t for s in real), max(s.t for s in real))
        out_dir = self._media_dir / "judge-frames" / row.id
        sets = []
        for index, window in enumerate(windows, start=1):
            sets.append(
                await window_frames(
                    video, window, out_dir, duration_s=duration,
                    health=chosen.health if chosen is not None else None, index=index,
                    total=len(windows), seen=seen,
                )
            )  # fmt: skip
        if not any(s.paths for s in sets):
            return None
        if chosen is not None and chosen.paths:
            # the frames chosen as without windows come second: whatever they show is
            # never lost by judging around the person (the detector misses people half
            # out of the picture)
            windows.insert(1, activity_window(chosen))
            sets.insert(1, chosen)
        logger.info(
            "%s: %.0f s clip judged in %d window(s) around the person (seen %.0f-%.0f s)",
            row.id, duration, len(windows), seen[0], seen[1],
        )  # fmt: skip
        return track, windows, sets

    async def _judge_windows(
        self,
        judge: Judge,
        case: Case,
        policy: PolicyConfig,
        planned: tuple[list[Sighting], list[Window], list[FrameSet]],
    ) -> tuple[Verdict, FrameSet, dict[str, Any]]:
        """Each window is judged in turn; one whose verdict wakes for anyone decides at
        once. Else the highest alerting level wins, else the first window that decided
        (the one with the last sighting). A cloud model is asked about every window side
        by side and its answers are weighed in the same order (`side_by_side`). Returns
        the verdict (with every window's calls and costs added up), the frames it was
        given, and what is kept on the event."""
        track, windows, sets = planned
        text: PolicyText = policy_text(policy, test_mode=case.household_unknown)
        judged: list[tuple[int, Verdict]] = []
        spent: list[Verdict] = []  # every verdict paid for, the ones asked side by side too
        held_back = 0
        usable = [index for index, frames in enumerate(sets) if frames.paths]
        if side_by_side(judge, case):
            # a cloud model answers calls side by side (ADR-0036): every window at once,
            # then decided as if judged in turn
            if len(usable) > BUSY_WINDOWS and self._others_waiting():
                held_back = len(sets) - usable[BUSY_WINDOWS]
                usable = usable[:BUSY_WINDOWS]
            spent = list(
                await asyncio.gather(
                    *(judge.judge(replace(case, frames=sets[index]), text) for index in usable)
                )
            )
            for index, verdict in zip(usable, spent, strict=True):
                judged.append((index, verdict))
                if counts_as_alert(policy, verdict) and early_may_alert(policy, verdict):
                    break
        else:
            for index in usable:
                if len(judged) >= BUSY_WINDOWS and self._others_waiting():
                    held_back = len(sets) - index  # other clips wait: the rest is not judged
                    break
                verdict = await judge.judge(replace(case, frames=sets[index]), text)
                judged.append((index, verdict))
                spent.append(verdict)
                if counts_as_alert(policy, verdict) and early_may_alert(policy, verdict):
                    break
        if not judged:
            empty = Verdict(alert=False, abstained=True, rationale="no window frames")
            return empty, sets[0], {"track": pack(track), "plan": []}
        order = list(policy.levels)

        def level_order(verdict: Verdict) -> int:
            return order.index(verdict.level) if verdict.level in order else len(order)

        alerting = [(i, v) for i, v in judged if counts_as_alert(policy, v)]
        decided = [(i, v) for i, v in judged if not v.abstained]
        usual = [(i, v) for i, v in decided if windows[i].activity]
        if alerting:
            index, verdict = min(alerting, key=lambda iv: level_order(iv[1]))
        elif usual:  # nothing alerts: the clip's verdict is the one it always had
            index, verdict = usual[0]
        elif decided:
            index, verdict = decided[0]
        else:
            index, verdict = judged[0]
        verdicts = [v for _i, v in judged]
        persons = [v.persons for v in verdicts if v.persons is not None]
        tokens_in = [v.tokens_in for v in spent if v.tokens_in is not None]
        tokens_out = [v.tokens_out for v in spent if v.tokens_out is not None]
        verdict = verdict.model_copy(
            update={
                "vlm_calls": sum(v.vlm_calls for v in spent),
                "images_sent": sum(v.images_sent for v in spent),
                "latency_s": round(sum(v.latency_s or 0.0 for v in spent), 3),
                "cost_usd": None
                if any(v.cost_usd is None for v in spent)
                else sum(v.cost_usd or 0.0 for v in spent),
                "tokens_in": sum(tokens_in) if tokens_in else None,
                "tokens_out": sum(tokens_out) if tokens_out else None,
                "persons": max(persons) if persons else None,
                "person_at_s": min(
                    [
                        *([track[0].t] if track else []),
                        *(v.person_at_s for v in verdicts if v.person_at_s is not None),
                    ],
                    default=None,
                ),
            }
        )
        record = {
            "track": pack(track),
            "plan": [
                {
                    **windows[i].record(),
                    "verdict": {
                        "label": v.label, "level": v.level, "alert": counts_as_alert(policy, v),
                        "abstained": v.abstained, "confidence": v.confidence,
                        "rationale": v.rationale, "route": v.route,
                    },
                }
                for i, v in judged
            ],
            "decided_by": index,
            "skipped": len(windows) - len(judged),
            "held_back": held_back,
        }  # fmt: skip
        return verdict, sets[index], record

    async def _calibrated(
        self, policy: PolicyConfig, verdict: Verdict, camera: str
    ) -> dict[str, Any] | None:
        """The calibration step that sends this alert to the digest, as kept on the event
        (`intent.calibration`); None when it wakes as the policy says."""
        if self._calibration is None:
            return None
        found = await self._calibration.effect(
            policy,
            {"label": verdict.label, "level": verdict.level, "confidence": verdict.confidence},
            camera,
        )
        return None if found is None else found.record()

    def _household(
        self, intent: dict[str, Any], policy: PolicyConfig, verdict: Verdict
    ) -> dict[str, Any] | None:
        """The household's quiet rule on this alert (`known_people: quiet`, ADR-0037)."""
        protect = (
            *self._config.understanding.preferences.protect,
            *self._config.calibration.protect,
        )
        return household_quiet(policy, verdict_record(policy, verdict), intent, protect=protect)

    async def _who_wakes(
        self, intent: dict[str, Any], alerting: list[tuple[PolicyConfig, Verdict]], row: EventRow
    ) -> tuple[PolicyConfig, Verdict]:
        """The alert the event is, and whether it wakes anyone: only the household, for
        sure (ADR-0037), sends it to the digest; else a calibration step (ADR-0020), a
        rule or the household's preference (ADR-0033) may. An alert of a policy the
        household's rule does not quiet goes first."""
        records = [self._household(intent, policy, verdict) for policy, verdict in alerting]
        waking = [i for i, record in enumerate(records) if not _quiets(record)]
        if not waking:  # everyone present is the household: the digest
            intent["lowered"] = records[0]
            self.status.lowered += 1
            return alerting[0]
        policy, verdict = alerting[waking[0]]
        calibrated = await self._calibrated(policy, verdict, row.camera)
        if calibrated is not None:  # confirmed, but for the digest (ADR-0020)
            intent["calibration"] = calibrated
        else:
            self._lower(intent, policy, verdict, row, household=records[waking[0]])
        return policy, verdict

    def _lower(
        self,
        intent: dict[str, Any],
        policy: PolicyConfig,
        verdict: Verdict,
        row: EventRow,
        *,
        household: dict[str, Any] | None = None,
    ) -> None:
        """`intent.lowered` when a `digest_only` rule or the judge's reading of the
        household's examples asks to send this alert to the digest (ADR-0033); with
        `kept` when a protection keeps it waking (vidette.preferences.guard). In test
        mode the household counts as strangers here too. `household`: the household's
        quiet rule asked and something kept it waking; kept unless a rule or a
        preference sends the alert to the digest."""
        found = lowering(
            policy,
            verdict_record(policy, verdict),
            testmode.alerting_people(intent),
            row.camera,
            row.started_at,
            settings=self._config.understanding.preferences,
            also_protect=self._config.calibration.protect,
        )
        if household is not None and (found is None or found.get("kept")):
            found = household
        if found is not None:
            intent["lowered"] = found
            self.status.lowered += 0 if found.get("kept") else 1

    def _timeline(
        self,
        previous: dict[str, Any],
        incident: Incident,
        started: float,
        results: list[tuple[PolicyConfig, Verdict]],
        *,
        prepared: float | None = None,
        answered: float | None = None,
    ) -> dict[str, float]:
        """Where the time went: the upstream stages, then the judge's. An early window's
        judge stages are kept under `early_*` next to the clip's.

        Judge stages: `judge_queued` (taken off the bus), `prefilter_started` and
        `prefilter_finished` (the pre-filter's look), `judge_started` (taken by the judge
        loop), `judge_prepared` (frames, faces and windows ready), `judge_answered` (the
        model's verdicts in), `judge_finished` (the album too: the event is written now)."""
        prefix = "early_" if incident.partial else ""
        timeline = {
            k: float(v) for k, v in (previous.get("timeline") or {}).items()
            if isinstance(v, int | float)
        }  # fmt: skip
        for key, value in incident.timeline.items():
            name = f"early_{key}" if incident.partial and key == "picked_up" else key
            timeline.setdefault(name, float(value))
        queued = self._queued.pop((incident.key, incident.partial), None)
        if queued is not None:
            timeline[f"{prefix}judge_queued"] = queued
        looked = self._prefiltered.pop((incident.key, incident.partial), None)
        if looked is not None:
            timeline[f"{prefix}prefilter_started"], timeline[f"{prefix}prefilter_finished"] = looked
        timeline[f"{prefix}judge_started"] = started
        if prepared is not None:
            timeline[f"{prefix}judge_prepared"] = prepared
        if answered is not None:
            timeline[f"{prefix}judge_answered"] = answered
        timeline[f"{prefix}judge_finished"] = self._clock()
        seen = [v.person_at_s for _p, v in results if v.person_at_s is not None]
        if seen and "person_seen" not in timeline:
            timeline["person_seen"] = incident.started_at + min(seen)
        return {key: round(value, 3) for key, value in timeline.items()}

    async def _fresh(self, event_id: str, intent: dict[str, Any]) -> dict[str, Any]:
        """`intent` with the pre-filter's newest decision on the event: the whole clip
        may have been looked at while its early window was judged."""
        current = await self._db.get_event(event_id)
        stored = (current.intent or {}) if current is not None else {}
        triage = stored.get("triage")
        if triage is not None:
            intent["triage"] = triage
        # written meanwhile by the incident and the bot; the camera's detector by the
        # pre-filter
        for key in ("incident", "review", "camera_ai", "presence"):
            if key in stored and key not in intent:
                intent[key] = stored[key]
        return intent

    async def _settle(
        self,
        event_id: str,
        state: EventState,
        summary: str | None,
        intent: dict[str, Any],
        policy: str | None,
        topic: str,
        *,
        second_opinion: bool = False,
    ) -> EventRow | None:
        """Write the event and publish `topic`; `second_opinion` marks an `event.updated`
        that only adds the local model's opinion (the bot redraws the alert's text)."""
        intent = await self._fresh(event_id, intent)
        await self._db.update_event(
            event_id, state=state.value, summary=summary, intent=intent, policy=policy
        )
        updated = await self._db.get_event(event_id)
        if updated is not None:
            payload = canonical_payload(updated, topic)
            if second_opinion:
                payload["second_opinion"] = True
            await self._bus.publish(topic, payload)
        return updated


async def album_frames(
    case: Case,
    chosen: FrameSet | None,
    verdict: Verdict | None,
    report: PeopleReport | None,
    out_dir: Path,
) -> list[dict[str, Any]]:
    """The frames an alert should show: where the subject is, not an empty street.

    First the best moment of each face the check found (the largest face first: that
    frame is where the person is closest and sharpest), extracted from the clip; then
    the judge's own frames that it said show what its verdict is about, clearest first.
    Frames closer than a second to one already picked are skipped. Empty when neither
    is known (no face, an older verdict): the bot then falls back to the judged frames
    from the first one with a person in it."""
    picks: list[dict[str, Any]] = []

    def taken(at: float | None) -> bool:
        return at is not None and any(
            isinstance(p["t"], float | int) and abs(p["t"] - at) < ALBUM_APART_S for p in picks
        )

    video = first_video(case)
    if report is not None and video is not None:
        faces = sorted(
            (s for s in report.seen if s.best_at_s is not None), key=lambda s: -s.face_px
        )
        for seen in faces:
            if len([p for p in picks if p["why"] == "face"]) >= ALBUM_FACES:
                break
            assert seen.best_at_s is not None
            if taken(seen.best_at_s):
                continue
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
                path = await extract_frame(video, seen.best_at_s, out_dir / f"face-{seen.n}.jpg")
            except (MediaToolError, OSError) as exc:
                logger.info("no album frame for face %d: %s", seen.n, exc)
                continue
            picks.append({"path": str(path), "t": seen.best_at_s, "why": "face"})
    if verdict is not None and chosen is not None:
        by_time = {at: path for path, at in chosen.timed() if at is not None}
        for at in verdict.subject_at_s:
            frame = by_time.get(at)
            if frame is None or taken(at):
                continue
            picks.append({"path": str(frame), "t": at, "why": "subject"})
    return picks[:ALBUM_MAX]


def verdict_record(policy: PolicyConfig, verdict: Verdict) -> dict[str, Any]:
    """One policy's verdict as kept in the event's `intent.verdicts`."""
    return {
        "policy": policy.name,
        "alert": counts_as_alert(policy, verdict),
        "model_said_alert": verdict.alert,
        "abstained": verdict.abstained,
        "label": verdict.label,
        "level": verdict.level,
        "persons": verdict.persons,
        "person_at_s": verdict.person_at_s,
        "subject_at_s": verdict.subject_at_s,
        "confidence": verdict.confidence,
        "rationale": verdict.rationale,
        "model": verdict.model,
        "latency_s": verdict.latency_s,
        "cost_usd": verdict.cost_usd,
        "tokens_in": verdict.tokens_in,
        "tokens_out": verdict.tokens_out,
        "calls": verdict.vlm_calls,
        "route": verdict.route,
        **(
            {"opinions": [o.model_dump(mode="json", exclude_none=True) for o in verdict.opinions]}
            if verdict.opinions
            else {}
        ),
        # someone at one of the household's vehicles (ADR-0032): which, how the policy's
        # rule read the person, and what the judge named when the rule replaced it; and
        # whether the household wants this, by its examples (ADR-0033)
        **{
            key: value
            for key, value in (
                ("household_vehicle", verdict.household_vehicle),
                ("vehicle_rule", verdict.vehicle_rule),
                ("named", verdict.named),
                ("owner_wants", verdict.owner_wants),
                ("second_look", verdict.second_look),
            )
            if value is not None
        },
    }


def _unpend(intent: dict[str, Any], why: str) -> bool:
    """Mark every opinion still pending in the event's verdicts as "no answer" (`why`);
    whether there was one."""
    changed = False
    verdicts = []
    for record in intent.get("verdicts") or []:
        if isinstance(record, dict) and isinstance(record.get("opinions"), list):
            record = dict(record)
            opinions = []
            for opinion in record["opinions"]:
                if isinstance(opinion, dict) and opinion.get("pending"):
                    opinion = {**opinion, "pending": False, "error": why}
                    changed = True
                opinions.append(opinion)
            record["opinions"] = opinions
        verdicts.append(record)
    if changed:
        intent["verdicts"] = verdicts
    return changed
