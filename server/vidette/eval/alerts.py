"""`vidette eval alerts`: the alerts the household rated, replayed through today's pipeline.

Every alert the bot sent can get an answer under it: since ADR-0033 👍 useful or 👎 not
useful with one reason (the description is wrong, right but not needed, ours, an animal,
passers-by, other); before it, 👍 right or 👎 wrong with a reason. Those answers are the
most honest test set a deployment has: each one is an alert that really went out, and a
person said whether it should have. Two things are read from each (vidette.preferences
.ratings): whether the verdict was right (`truth`: useful, or right but not needed, is
right; the description wrong, ours, an animal, passers-by, other are wrong; not useful
without a reason is not known) and whether the alert was useful (`useful`; for answers
given before ADR-0033 read from right and wrong, `useful_said` false). This module

1. **builds the set** from a service's database (read-only): one entry per rated event,
   with its clip, the level and scenario it was sent for, and the answers (right or
   wrong, the reasons). Recipients' chat ids are not copied; two answers to one event
   (two recipients) are merged, and a right/wrong disagreement is kept as `disputed`;
2. **replays** each clip through the pipeline the config describes *now*: the
   pre-filter, the frames, the windows around a person, the face check and the judge,
   with the same prompts, in a throw-away database (the real `VerdictWorker`, so nothing
   is re-implemented; the stronger second look of ADR-0042 too, when the config has
   one), then the Telegram routing (`wake`, known people);
3. **reports** how many of the wrong alerts would still go out, how many of the right
   ones would, the precision of what would go out, and the same per reason; the same
   for useful and not useful alerts; and how useful the rated alerts were, by camera,
   scenario and time of day, over the last 24 hours, 7 days and all. With two
   judges (`understanding.judge.mode: compare`, ADR-0027) it also scores each way of
   deciding side by side: an alert from either, the cloud decides, the local model
   decides. `--opinions` does that without replaying anything, from the opinions the
   service kept on each rated alert while it ran in compare mode.

Replays are cached per event under a fingerprint of everything that can change a
verdict (policies, judge, pre-filter, windows, face check, onboard camera AI, the
source of the modules that decide): a second run with the same pipeline calls no model.
`--set key=value` overrides change the fingerprint, so a variant is measured next to
the baseline without editing the config.

Not replayed (said in the report): the early window of a recording (only the whole clip
is judged), calibration steps and the household's examples (ADR-0033: both come from
these same answers), quiet hours, the recurrence rule (it needs the identity store as it
was that day) and the other cameras' context. A policy's `digest_only` rules are part of
the policy, so they are applied. The database and the clips are only read.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import shutil
import sqlite3
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from vidette import testmode
from vidette.core.config import VidetteConfig, VlmBackend, Wake
from vidette.core.events import InProcessEventBus
from vidette.core.incidents import Incident
from vidette.db import Database, EventRow, read_events
from vidette.events.intake import EventIntake
from vidette.people.quiet import household_quiet
from vidette.preferences import metrics as usefulness
from vidette.preferences.guard import lowering
from vidette.preferences.ratings import read as read_rating
from vidette.telegram.routing import alerting_verdict, decide, known_only
from vidette.verdicts import compare
from vidette.verdicts.base import Judge

SET_FILE = "set.json"
SET_VERSION = 1
Truth = Literal["right", "wrong", "disputed", "unknown"]
JudgeFactory = Callable[[VlmBackend], Judge]
Say = Callable[[str], None]

# The modules whose code decides a replayed verdict: a change to any of them is a new
# pipeline, so cached replays are not reused.
_DECIDING = (
    "verdicts/vlm.py",
    "verdicts/worker.py",
    "verdicts/windows.py",
    "verdicts/frames.py",
    "verdicts/routed.py",
    "verdicts/vehicles.py",
    "vlm/claude.py",
    "triage/rules.py",
    "triage/observe.py",
    "triage/detector.py",
    "telegram/routing.py",
    "preferences/guard.py",
    "people/check.py",
    "people/quiet.py",
    "people/references.py",
    "cameraai/evidence.py",
)


@dataclass(frozen=True)
class RatedAlert:
    """One rated alert of the set (`set.json`)."""

    event_id: str
    camera: str
    at: float  # the event's start, epoch seconds
    clip: str | None  # the clip the event was judged on, when the database knows it
    truth: Truth
    reasons: tuple[str, ...] = ()  # why it was wrong, as the recipients said (codes)
    answers: int = 0  # how many answers it got
    level: str | None = None  # the level it was sent at
    label: str | None = None  # the scenario it was sent for
    camera_ai: dict[str, Any] | None = None  # what the camera's own detector said then
    # whether it was useful (ADR-0033); None when the recipients disagreed or no answer
    # said; `useful_said` false when read from an answer given before ADR-0033
    useful: bool | None = None
    useful_said: bool = False

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> RatedAlert:
        useful = data.get("useful")
        if not isinstance(useful, bool):  # a set built before ADR-0033: from the truth
            useful = {"right": True, "wrong": False}.get(str(data.get("truth")))
        return cls(
            event_id=str(data["event_id"]),
            camera=str(data["camera"]),
            at=float(data["at"]),
            clip=data.get("clip"),
            truth=data["truth"],
            reasons=tuple(data.get("reasons") or ()),
            answers=int(data.get("answers") or 0),
            level=data.get("level"),
            label=data.get("label"),
            camera_ai=data.get("camera_ai"),
            useful=useful,
            useful_said=data.get("useful_said") is True,
        )


def _merge_truth(answers: Iterable[str]) -> Truth:
    said = set(answers)
    if not said:
        return "unknown"
    if said == {"right"}:
        return "right"
    if said == {"wrong"}:
        return "wrong"
    return "disputed"


def build_set(database: Path) -> list[RatedAlert]:
    """Every alert the bot sent that got a rating (useful or not, ADR-0033) or an answer
    (right or wrong, before it), one entry per event, oldest first (read-only). Channel
    tests (`vidette telegram try`) and the events of test mode (`/test` in the bot,
    vidette.testmode) are left out; an answer "it was me, a test" on a real alert stays
    a real answer."""
    if not database.is_file():
        raise FileNotFoundError(f"no database at {database}")
    conn = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    with contextlib.closing(conn):
        rows = conn.execute(
            "SELECT event_id, level, data FROM telegram_messages"
            " WHERE kind IN ('alert', 'collapsed') AND event_id IS NOT NULL ORDER BY id"
        ).fetchall()
    answers: dict[str, list[str]] = {}
    useful: dict[str, list[tuple[bool, bool]]] = {}  # (useful, said) per answer
    reasons: dict[str, list[str]] = {}
    levels: dict[str, str | None] = {}
    for row in rows:
        data = json.loads(row["data"] or "{}")
        rating = read_rating(data)
        if rating is None:
            continue
        event_id = str(row["event_id"])
        answers.setdefault(event_id, [])
        if rating.correct is not None:
            answers[event_id].append("right" if rating.correct else "wrong")
        if rating.useful is not None:
            useful.setdefault(event_id, []).append((rating.useful, rating.said))
        if rating.reason and (rating.correct is False or rating.useful is False):
            reasons.setdefault(event_id, []).append(rating.reason)
        levels.setdefault(event_id, row["level"])
    events = {r.id: r for r in read_events(database) if r.id in answers}
    found: list[RatedAlert] = []
    for event_id, said in answers.items():
        row = events.get(event_id)
        if row is None or testmode.is_test(row.intent):
            continue
        truth = _merge_truth(said)
        rated = {u for u, _said in useful.get(event_id, [])}
        was_useful = rated.pop() if len(rated) == 1 else None
        verdict = alerting_verdict(row.intent, row.policy)
        camera_ai = (row.intent or {}).get("camera_ai")
        found.append(
            RatedAlert(
                event_id=event_id,
                camera=row.camera,
                at=row.started_at,
                clip=row.clip_path or row.source_ref,
                truth=truth,
                reasons=tuple(dict.fromkeys(reasons.get(event_id, []))),
                answers=max(len(said), len(useful.get(event_id, []))),
                level=levels.get(event_id) or verdict.get("level"),
                label=verdict.get("label") if isinstance(verdict.get("label"), str) else None,
                camera_ai=camera_ai if isinstance(camera_ai, dict) else None,
                useful=was_useful,
                useful_said=any(s for _u, s in useful.get(event_id, [])),
            )
        )
    return sorted(found, key=lambda a: a.at)


def write_set(alerts: Sequence[RatedAlert], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / SET_FILE
    payload = {
        "version": SET_VERSION,
        "built_at": time.time(),
        "alerts": [asdict(a) for a in alerts],
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path


def read_set(out_dir: Path) -> list[RatedAlert]:
    path = out_dir / SET_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != SET_VERSION:
        raise ValueError(f"{path}: set version {data.get('version')}, expected {SET_VERSION}")
    return [RatedAlert.from_json(a) for a in data.get("alerts") or []]


# --- the replay -------------------------------------------------------------------------


@dataclass
class Replayed:
    """What today's pipeline does with one rated alert's clip."""

    event_id: str
    fires: bool  # an alert would go out to someone
    state: str  # the event after the judge: confirmed | dismissed | observed | missing
    route: str | None = None  # alert | digest, for a confirmed event
    triage: dict[str, Any] | None = None  # class, reason, why
    verdict: dict[str, Any] | None = None  # label, level, alert, confidence, persons, ...
    known_only: bool = False  # the face check recognized everyone the judge counted
    camera_ai: dict[str, Any] | None = None
    calls: int = 0
    seconds: float = 0.0
    note: str | None = None  # why it could not be replayed
    cost_usd: float | None = None  # what the model calls of these verdicts cost, if priced
    routes: list[str] = field(default_factory=list)  # who judged: cloud, local, ... (ADR-0026)
    # with two judges (ADR-0027): whether each alone would have woken someone (None: it
    # gave no opinion); None when the verdict has no pair of opinions
    alone: dict[str, bool | None] | None = None

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Replayed:
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


def _source_hash() -> str:
    root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for name in _DECIDING:
        path = root / name
        digest.update(name.encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def fingerprint(config: VidetteConfig, *, judge: str) -> str:
    """A short hash of everything that can change a replayed verdict (see the module
    docs). The judge's key is part of the hash, never stored."""
    understanding = config.understanding
    parts = {
        "judge": judge,
        "policies": [p.model_dump(mode="json") for p in config.policies],
        "vlm": understanding.vlm.model_dump(mode="json"),
        "route": understanding.judge.model_dump(mode="json"),
        "triage": understanding.triage.model_dump(mode="json"),
        "windows": understanding.windows.model_dump(mode="json"),
        "camera_ai": understanding.camera_ai.model_dump(mode="json"),
        "household": understanding.household.model_dump(mode="json"),
        "people": config.people.model_dump(mode="json", exclude={"identities"}),
        "code": _source_hash(),
    }
    text = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def would_wake(config: VidetteConfig, row: EventRow) -> tuple[bool, str | None]:
    """Whether the Telegram routing would wake anyone for this event (as
    `TelegramService.notify_event` decides, without quiet hours and calibration): the
    level, the household's quiet rule (ADR-0037) and the policy's digest_only rules."""
    if row.state != "confirmed":
        return False, None
    verdict = alerting_verdict(row.intent, row.policy)
    policy = next(
        (p for p in config.policies if p.name == (row.policy or verdict.get("policy"))), None
    )
    wake = policy.wake_for(verdict.get("label")) if policy is not None else Wake.unless_quiet
    people = (row.intent or {}).get("people")
    people = people if isinstance(people, Mapping) and "seen" in people else None
    persons = verdict.get("persons") if isinstance(verdict.get("persons"), int) else None
    route = decide(wake, people, persons, quiet=False)
    if route == "alert" and policy is not None:  # only the household, for sure (ADR-0037)
        protect = (*config.understanding.preferences.protect, *config.calibration.protect)
        found = household_quiet(policy, verdict, row.intent, protect=protect)
        if found is not None and not found.get("kept"):
            route = "digest"
    if route == "alert" and policy is not None:  # the policy's digest_only (ADR-0033)
        settings = config.understanding.preferences.model_copy(update={"enabled": False})
        found = lowering(
            policy, verdict, people, row.camera, row.started_at, settings=settings,
            also_protect=config.calibration.protect,
        )  # fmt: skip
        if found is not None and not found.get("kept"):
            route = "digest"
    return route == "alert", route


def _verdict_summary(row: EventRow) -> dict[str, Any] | None:
    verdicts = [v for v in (row.intent or {}).get("verdicts") or [] if isinstance(v, dict)]
    if not verdicts:
        return None
    verdict = alerting_verdict(row.intent, row.policy)
    keys = (
        "policy", "label", "level", "alert", "abstained", "confidence", "persons", "rationale",
        "household_vehicle", "vehicle_rule", "named", "second_look",
    )  # fmt: skip
    found = {k: verdict.get(k) for k in keys if k in verdict}
    plan = ((row.intent or {}).get("windows") or {}).get("plan")
    if all(isinstance(v.get("calls"), int) for v in verdicts):
        found["calls"] = sum(int(v["calls"]) for v in verdicts)  # every call, every window
    elif isinstance(plan, list) and plan:
        found["calls"] = len(plan)  # one call per window judged
    else:
        found["calls"] = sum(1 for v in verdicts if v.get("model") or v.get("latency_s"))
    costs = [float(v["cost_usd"]) for v in verdicts if isinstance(v.get("cost_usd"), int | float)]
    found["cost_usd"] = sum(costs) if costs else None
    found["routes"] = [str(v["route"]) for v in verdicts if v.get("route")]
    return found


async def _no_emit(kind: str, payload: dict[str, Any]) -> None:
    return None


class Replayer:
    """Runs rated alerts' clips through a `VerdictWorker` on a throw-away database.

    `history` is the live database's events (read-only), used to warm the pre-filter's
    memory with what it had learned before each event, as the service had."""

    def __init__(
        self,
        config: VidetteConfig,
        *,
        judges: JudgeFactory,
        work_dir: Path,
        history: Sequence[EventRow],
        people: Any | None = None,  # a FaceCheck (vidette.verdicts.worker)
        detector: Any | None = None,  # the pre-filter's ObjectDetector, shared by events
        backend: VlmBackend = VlmBackend.local,
        second_look: Judge | None = None,  # ADR-0042's stronger look at an alert
    ) -> None:
        self._config = config
        self._second_look = second_look
        self._judges = judges
        self._work_dir = work_dir
        self._history = sorted(history, key=lambda r: r.started_at)
        self._by_id = {r.id: r for r in history}
        self._people = people
        self._detector = detector
        self._backend = backend
        self._judge: Judge | None = None

    def _shared_judge(self, backend: VlmBackend) -> Judge:
        if self._judge is None:
            self._judge = self._judges(backend)
        return self._judge

    def _incident(self, alert: RatedAlert, row: EventRow) -> Incident | None:
        from vidette.triage.replay import case_for_event

        case = case_for_event(self._config, row)
        return case.incident if case is not None else None

    def _triager(self, before: float) -> Any | None:
        settings = self._config.understanding.triage
        if not settings.enabled:
            return None
        from vidette.triage.service import Triager

        work_dir = self._work_dir / "triage"
        work_dir.mkdir(parents=True, exist_ok=True)
        triager = Triager(settings, self._detector, work_dir=work_dir)
        earlier = [r for r in self._history if r.started_at < before]
        triager.warm(earlier)
        triager.warm_fixtures(earlier)
        return triager

    async def replay(self, alert: RatedAlert) -> Replayed:
        from vidette.verdicts.worker import VerdictWorker

        row = self._by_id.get(alert.event_id)
        if row is None:
            return Replayed(alert.event_id, False, "missing", note="not in the database")
        incident = self._incident(alert, row)
        if incident is None:
            return Replayed(alert.event_id, False, "missing", note="the clip is gone")
        folder = self._work_dir / "events" / alert.event_id
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        db = Database(folder / "replay.db")
        await db.connect()
        try:
            bus = InProcessEventBus()
            intake = EventIntake(db, bus, media_dir=folder / "media")
            await intake.handle("incident.closed", incident.model_dump(mode="json"))
            backend = self._backend

            async def resolver() -> VlmBackend:
                return backend

            at = (incident.ended_at or incident.started_at) + 1.0
            stored_ai = (row.intent or {}).get("camera_ai")
            worker = VerdictWorker(
                self._config, bus, db, emit=_no_emit, backend=resolver,
                judges=self._shared_judge, media_dir=folder / "media",
                clock=lambda: at, people=self._people,
                triage=self._triager(row.started_at),
                camera_ai=_StoredCameraAi(
                    self._config, stored_ai if isinstance(stored_ai, dict) else None
                ),
                second_look=self._second_look,
            )  # fmt: skip
            started = time.monotonic()
            klass = await worker.triage(incident) if worker.has_triage else None
            if klass is None or klass.value != "skip":  # `later`: as if the slot were idle
                await worker.handle(incident)
                await worker.drain_second_opinions()  # the local model's, with two judges
            seconds = time.monotonic() - started
            replayed = await db.get_event_by_source(incident.source, incident.source_id)
        finally:
            await db.close()
            for suffix in ("", "-wal", "-shm"):
                with contextlib.suppress(OSError):
                    (folder / f"replay.db{suffix}").unlink()
        if replayed is None:
            return Replayed(alert.event_id, False, "missing", note="no event after intake")
        fires, route = would_wake(self._config, replayed)
        intent = replayed.intent or {}
        triage = intent.get("triage")
        verdict = _verdict_summary(replayed)
        people = intent.get("people")
        persons = verdict.get("persons") if verdict else None
        return Replayed(
            event_id=alert.event_id,
            fires=fires,
            state=replayed.state,
            route=route,
            triage={k: triage.get(k) for k in ("class", "reason", "why")}
            if isinstance(triage, dict)
            else None,
            verdict=verdict,
            known_only=known_only(
                people if isinstance(people, Mapping) and "seen" in people else None,
                persons if isinstance(persons, int) else None,
            ),
            camera_ai=intent.get("camera_ai")
            if isinstance(intent.get("camera_ai"), dict)
            else None,
            calls=int(verdict.get("calls") or 0) if verdict else 0,
            seconds=round(seconds, 1),
            cost_usd=verdict.get("cost_usd") if verdict else None,
            routes=list(verdict.get("routes") or []) if verdict else [],
            alone=judged_alone(self._config, replayed),
        )


def judged_alone(config: VidetteConfig, row: EventRow) -> dict[str, bool | None] | None:
    """Whether the cloud and the local model alone would have woken someone for this
    event (vidette.verdicts.compare); None without both opinions on it."""
    found = compare.pair(row)
    if found is None:
        return None
    cloud, local = found
    return {"cloud": compare.alone(config, row, cloud), "local": compare.alone(config, row, local)}


def recorded_pairs(
    config: VidetteConfig, alerts: Sequence[RatedAlert], history: Sequence[EventRow]
) -> list[tuple[RatedAlert, dict[str, bool | None] | None]]:
    """Each rated alert with what the service kept: whether each judge alone would have
    sent it (`--opinions`: nothing is replayed)."""
    by_id = {r.id: r for r in history}
    return [
        (a, judged_alone(config, by_id[a.event_id]) if a.event_id in by_id else None)
        for a in alerts
    ]


RULE_WORDS = {
    "either": "either (an alert from either goes out)",
    "cloud": "cloud decides (its no stops the local alert)",
    "local": "local decides (its no stops the cloud alert)",
}


def render_side_by_side(
    pairs: Sequence[tuple[RatedAlert, dict[str, bool | None] | None]], *, source: str
) -> list[str]:
    """Each way of deciding scored on the rated alerts that have both opinions."""
    scored = [(a, p) for a, p in pairs if p is not None]
    items = [(a.truth, p.get("cloud"), p.get("local")) for a, p in scored]
    lines = [
        f"two judges side by side ({source}): {len(scored)} of {len(pairs)} rated alert(s) "
        "have both opinions",
    ]
    if not scored:
        return [*lines, "  nothing to compare yet: run in understanding.judge.mode: compare"]
    lines.append(f"  {'who decides':<46} {'right kept':<12} {'wrong firing':<14} precision")
    for rule in compare.score_rules(items):
        precision = "-" if rule.precision is None else f"{rule.precision:.2f}"
        lines.append(
            f"  {RULE_WORDS[rule.rule]:<46} {f'{rule.right_fire}/{rule.right}':<12} "
            f"{f'{rule.wrong_fire}/{rule.wrong}':<14} {precision}"
        )
    useful = [
        ("right" if a.useful else "wrong", p.get("cloud"), p.get("local"))
        for a, p in scored
        if a.useful is not None
    ]
    if useful:
        lines.append(f"  {'by usefulness: who decides':<46} {'useful kept':<12} "
                     f"{'not useful':<14} share useful")  # fmt: skip
        for rule in compare.score_rules(useful):
            share = "-" if rule.precision is None else f"{rule.precision:.2f}"
            lines.append(
                f"  {RULE_WORDS[rule.rule]:<46} {f'{rule.right_fire}/{rule.right}':<12} "
                f"{f'{rule.wrong_fire}/{rule.wrong}':<14} {share}"
            )
    for judge in ("cloud", "local"):
        rated = [(t, p.get(judge)) for t, p in ((a.truth, p) for a, p in scored)]
        sure = [(t, f) for t, f in rated if t in ("right", "wrong") and f is not None]
        right = sum(1 for t, f in sure if f == (t == "right"))
        lines.append(f"  the {judge} judge alone was right about {right} of {len(sure)}")
    disagree = [
        (a, p)
        for a, p in scored
        if p.get("cloud") is not None and p.get("cloud") != p.get("local")
    ]  # pairs, never a dict keyed by alert: an alert holds a dict and cannot be a key
    if disagree:
        lines.append("  where they disagreed:")
        for alert, p in disagree:
            when = time.strftime("%d.%m %H:%M", time.localtime(alert.at))
            said = ", ".join(f"{j} {'alert' if p.get(j) else 'quiet'}" for j in ("cloud", "local"))
            lines.append(f"    {when} {alert.camera:<11} {alert.event_id} {alert.truth:<8} {said}")
    return lines


class _StoredCameraAi:
    """The camera's own detector as the service recorded it on the event: a replay
    cannot ask a camera about the past. Applied as the config says (`onboard_ai`)."""

    def __init__(self, config: VidetteConfig, record: dict[str, Any] | None) -> None:
        self._settings = config.understanding.camera_ai
        self._record = record

    def uses(self, camera: str) -> bool:
        found = self._settings.cameras.get(camera)
        return found is not None and found.onboard_ai

    @property
    def animal_max_person(self) -> float:
        return self._settings.animal_max_person

    async def evidence(
        self, camera: str, started_at: float, ended_at: float | None
    ) -> dict[str, Any] | None:
        return self._record


ReplayOne = Callable[[RatedAlert], Awaitable[Replayed]]


async def replay_all(
    alerts: Sequence[RatedAlert],
    replay: ReplayOne,
    cache_dir: Path,
    *,
    refresh: bool = False,
    say: Say = print,
) -> list[Replayed]:
    """Each alert replayed once per fingerprint (`cache_dir`), oldest first; a cached
    replay is read back. A replay that fails is reported as `missing` and not cached."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    results: list[Replayed] = []
    for index, alert in enumerate(alerts, start=1):
        path = cache_dir / f"{alert.event_id}.json"
        if path.is_file() and not refresh:
            with contextlib.suppress(ValueError, TypeError, KeyError):
                results.append(Replayed.from_json(json.loads(path.read_text(encoding="utf-8"))))
                continue
        try:
            result = await replay(alert)
        except Exception as exc:  # one bad clip never stops the run
            say(f"  {index}/{len(alerts)} {alert.event_id}: failed ({type(exc).__name__}: {exc})")
            results.append(Replayed(alert.event_id, False, "missing", note=f"error: {exc}"[:200]))
            continue
        if result.state != "missing" and not _abstained(result):
            path.write_text(json.dumps(asdict(result), ensure_ascii=False), encoding="utf-8")
        verdict = result.verdict or {}
        say(
            f"  {index}/{len(alerts)} {alert.event_id} {alert.camera} {alert.truth}: "
            f"{'FIRES' if result.fires else 'quiet'} · {result.state}"
            f" · {verdict.get('label') or (result.triage or {}).get('reason') or '-'}"
            f" · {result.calls} call(s), {result.seconds:.0f} s"
        )
        results.append(result)
    return results


def _abstained(result: Replayed) -> bool:
    """A verdict the judge never gave (a timeout, a full server): not worth keeping."""
    verdict = result.verdict
    return result.state == "observed" and verdict is not None and bool(verdict.get("abstained"))


# --- the report -------------------------------------------------------------------------


def wilson(successes: int, total: int, z: float = 1.96) -> tuple[float, float] | None:
    if total <= 0:
        return None
    p = successes / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass
class AlertScore:
    """The numbers of one replay of the set."""

    right: int = 0
    right_fire: int = 0
    wrong: int = 0
    wrong_fire: int = 0
    disputed: int = 0
    disputed_fire: int = 0
    unknown: int = 0  # not useful, no reason: the verdict's correctness is not known
    unknown_fire: int = 0
    # usefulness (ADR-0033): useful alerts that would still go out, not useful ones too
    useful: int = 0
    useful_fire: int = 0
    not_useful: int = 0
    not_useful_fire: int = 0
    missing: int = 0
    calls: int = 0
    cost_usd: float = 0.0  # of the priced verdicts
    unpriced: int = 0  # verdicts with model calls and no known cost
    routes: dict[str, int] = field(default_factory=dict)  # how the verdicts were reached
    by_reason: dict[str, tuple[int, int]] = field(default_factory=dict)  # reason → (fire, all)
    lost: list[str] = field(default_factory=list)  # right alerts that would not fire
    kept_wrong: list[str] = field(default_factory=list)
    lost_useful: list[str] = field(default_factory=list)  # useful alerts that would not fire

    @property
    def precision(self) -> float | None:
        fired = self.right_fire + self.wrong_fire
        return self.right_fire / fired if fired else None

    @property
    def recall(self) -> float | None:
        return self.right_fire / self.right if self.right else None

    def as_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["precision"] = self.precision
        data["recall"] = self.recall
        data["by_reason"] = {k: {"fire": f, "all": a} for k, (f, a) in self.by_reason.items()}
        return data


def score(alerts: Sequence[RatedAlert], results: Sequence[Replayed]) -> AlertScore:
    by_id = {r.event_id: r for r in results}
    found = AlertScore()
    reasons: dict[str, list[int]] = {}
    for alert in alerts:
        result = by_id.get(alert.event_id)
        if result is None or result.state == "missing":
            found.missing += 1
            continue
        fires = int(result.fires)
        found.calls += result.calls
        if result.cost_usd is not None:
            found.cost_usd += result.cost_usd
        elif result.calls:
            found.unpriced += 1
        for route in result.routes:
            kind = route.split(" (", 1)[0]
            found.routes[kind] = found.routes.get(kind, 0) + 1
        if alert.truth == "right":
            found.right += 1
            found.right_fire += fires
            if not fires:
                found.lost.append(alert.event_id)
        elif alert.truth == "wrong":
            found.wrong += 1
            found.wrong_fire += fires
            if fires:
                found.kept_wrong.append(alert.event_id)
            for reason in alert.reasons or ("(no reason)",):
                counts = reasons.setdefault(reason, [0, 0])
                counts[0] += fires
                counts[1] += 1
        elif alert.truth == "unknown":
            found.unknown += 1
            found.unknown_fire += fires
        else:
            found.disputed += 1
            found.disputed_fire += fires
        if alert.useful is True:
            found.useful += 1
            found.useful_fire += fires
            if not fires:
                found.lost_useful.append(alert.event_id)
        elif alert.useful is False:
            found.not_useful += 1
            found.not_useful_fire += fires
    found.by_reason = {
        k: (v[0], v[1]) for k, v in sorted(reasons.items(), key=lambda kv: -kv[1][1])
    }
    return found


def _ratio(a: int, b: int) -> str:
    interval = wilson(a, b)
    if interval is None:
        return f"{a}/{b}"
    return f"{a}/{b} = {a / b:.2f} (95% CI {interval[0]:.2f} to {interval[1]:.2f})"


def render(
    alerts: Sequence[RatedAlert],
    results: Sequence[Replayed],
    *,
    fingerprint: str,
    judge: str,
    compare: Mapping[str, Sequence[Replayed]] | None = None,
) -> str:
    """The plain-text report (see the module docs)."""
    found = score(alerts, results)
    by_id = {r.event_id: r for r in results}
    truths = Counter(a.truth for a in alerts)
    unknown = f", {truths['unknown']} not known" if truths["unknown"] else ""
    lines = [
        f"rated alerts: {len(alerts)} events ({truths['right']} right, {truths['wrong']} wrong, "
        f"{truths['disputed']} disputed{unknown})",
        f"pipeline {fingerprint} · judge {judge} · {found.calls} model call(s) in these verdicts",
        *_spend(found),
        "",
        "today's pipeline on the clips of alerts that went out:",
        f"  right alerts that would still fire (recall):   {_ratio(found.right_fire, found.right)}",
        f"  wrong alerts that would still fire:            {_ratio(found.wrong_fire, found.wrong)}",
        f"  wrong alerts removed:                          {found.wrong - found.wrong_fire}",
        f"  precision of what would fire:                  "
        f"{_ratio(found.right_fire, found.right_fire + found.wrong_fire)}",
        "  (when they went out: every one fired, precision "
        f"{_ratio(found.right, found.right + found.wrong)})",
    ]
    if found.disputed:
        lines.append(
            f"  disputed (recipients disagreed), would fire: {found.disputed_fire}/{found.disputed}"
        )
    if found.unknown:
        lines.append(
            f"  not useful, no reason (right or wrong not known), would fire: "
            f"{found.unknown_fire}/{found.unknown}"
        )
    if found.useful or found.not_useful:
        lines += [
            "",
            "by usefulness (ADR-0033):",
            f"  useful alerts that would still fire:           "
            f"{_ratio(found.useful_fire, found.useful)}",
            f"  not useful alerts that would still fire:       "
            f"{_ratio(found.not_useful_fire, found.not_useful)}",
        ]
    if found.missing:
        lines.append(f"  not replayed (clip gone, error): {found.missing}")
    lines += ["", "wrong alerts by the reason given (would still fire / all):"]
    for reason, (fire, total) in found.by_reason.items():
        lines.append(f"  {reason:<14} {fire}/{total}")
    if found.lost:
        lines += ["", "RIGHT alerts that would NOT fire (must be none before a change ships):"]
        lines += [f"  {_line(a, by_id)}" for a in alerts if a.event_id in found.lost]
    useful_lost = [e for e in found.lost_useful if e not in found.lost]
    if useful_lost:
        lines += ["", "USEFUL alerts that would NOT fire:"]
        lines += [f"  {_line(a, by_id)}" for a in alerts if a.event_id in useful_lost]
    lines += ["", "every alert:"]
    lines += [f"  {_line(a, by_id)}" for a in alerts]
    pairs = [(a, by_id[a.event_id].alone if a.event_id in by_id else None) for a in alerts]
    if any(p is not None for _a, p in pairs):
        lines += ["", *render_side_by_side(pairs, source="this replay")]
    if compare:
        lines += ["", "compared with (same set):"]
        for name, other in compare.items():
            other_score = score(alerts, other)
            lines.append(
                f"  {name:<24} right {other_score.right_fire}/{other_score.right} · "
                f"wrong {other_score.wrong_fire}/{other_score.wrong} · "
                f"missing {other_score.missing}"
            )
    lines += ["", *render_usefulness(alerts)]
    lines += [
        "",
        "not replayed: early windows, calibration and the household's examples (both come "
        "from these answers), quiet hours, the recurrence rule, other cameras' context; a "
        "pre-filter `later` clip is judged as if the slot were idle",
    ]
    return "\n".join(lines) + "\n"


def _rated(alerts: Sequence[RatedAlert]) -> list[usefulness.Rated]:
    return [
        usefulness.Rated(
            camera=a.camera, scenario=a.label, at=a.at, useful=a.useful, said=a.useful_said,
            reason=a.reasons[0] if a.reasons else None,
        )
        for a in alerts
        if a.useful is not None
    ]  # fmt: skip


def render_usefulness(alerts: Sequence[RatedAlert], *, now: float | None = None) -> list[str]:
    """How useful the rated alerts were (as rated, nothing replayed): in all, by camera,
    by scenario and by time of day, over the last 24 hours, 7 days and the whole set."""
    now = time.time() if now is None else now
    rated = _rated(alerts)
    spans = (
        ("24 h", usefulness.tally(rated, since=now - 86400)),
        ("7 d", usefulness.tally(rated, since=now - 7 * 86400)),
        ("all", usefulness.tally(rated)),
    )
    whole = spans[-1][1]
    if not whole.total.rated:
        return ["useful rate of the rated alerts: no alert says whether it was useful"]
    old = f"; {whole.inferred} read from old right/wrong answers" if whole.inferred else ""
    lines = [
        "useful rate of the rated alerts (useful/rated: 24 h · 7 d · all" + old + "):",
        "  " + f"{'in all':<24} " + " · ".join(t.total.text() for _n, t in spans),
    ]

    def by(title: str, found: usefulness.Usefulness) -> dict[str, usefulness.Tally]:
        return {
            "camera": found.by_camera, "scenario": found.by_scenario, "time of day": found.by_time
        }[title]  # fmt: skip

    for title in ("camera", "scenario", "time of day"):
        lines.append(f"  by {title}:")
        keys = list(by(title, whole))
        if title != "time of day":
            keys.sort(key=lambda k: -by(title, whole)[k].rated)
        for key in keys:
            cells = [by(title, t)[key].text() if key in by(title, t) else "0/0" for _n, t in spans]
            lines.append(f"    {key:<22} " + " · ".join(cells))
    if whole.reasons:
        said = ", ".join(f"{k} {v}" for k, v in whole.reasons.most_common())
        lines.append(f"  not useful, why: {said}")
    return lines


def _spend(found: AlertScore) -> list[str]:
    """What the verdicts cost and who gave them, when a cloud judge was involved."""
    lines = []
    if found.cost_usd or found.unpriced:
        unknown = f", {found.unpriced} verdict(s) without prices" if found.unpriced else ""
        lines.append(f"cost of these verdicts: ${found.cost_usd:.4f}{unknown}")
    if found.routes:
        said = ", ".join(f"{k} {n}" for k, n in sorted(found.routes.items(), key=lambda kv: -kv[1]))
        lines.append(f"who judged (per policy verdict): {said}")
    return lines


def _line(alert: RatedAlert, by_id: Mapping[str, Replayed]) -> str:
    result = by_id.get(alert.event_id)
    when = time.strftime("%d.%m %H:%M", time.localtime(alert.at))
    was = f"{alert.label or '-'}/{alert.level or '-'}"
    reasons = ",".join(alert.reasons)
    if result is None or result.state == "missing":
        now = f"not replayed ({result.note if result else 'no result'})"
    else:
        verdict = result.verdict or {}
        triage = result.triage or {}
        now = (
            f"{'FIRES' if result.fires else 'quiet'} {result.state}"
            f" {verdict.get('label') or '-'}/{verdict.get('level') or '-'}"
            f" pre-filter {triage.get('class') or '-'}:{triage.get('reason') or '-'}"
            + (" known" if result.known_only else "")
            + (
                f" vehicle {verdict['household_vehicle']}:{verdict.get('vehicle_rule') or '-'}"
                if verdict.get("household_vehicle")
                else ""
            )
            + (f" [{'; '.join(result.routes)}]" if result.routes else "")
        )
    truth = alert.truth + (f"({reasons})" if reasons else "")
    if alert.useful is not None:
        truth += " useful" if alert.useful else " not-useful"
    return f"{when} {alert.camera:<11} {alert.event_id} {truth:<33} sent {was:<34} now {now}"


def render_json(
    alerts: Sequence[RatedAlert], results: Sequence[Replayed], *, fingerprint: str, judge: str
) -> dict[str, Any]:
    return {
        "fingerprint": fingerprint,
        "judge": judge,
        "score": score(alerts, results).as_json(),
        "usefulness": usefulness.tally(_rated(alerts)).as_json(),
        "alerts": [
            {"alert": asdict(a), "replayed": asdict(r) if r is not None else None}
            for a in alerts
            for r in [next((x for x in results if x.event_id == a.event_id), None)]
        ],
    }
