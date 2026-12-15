"""The Telegram bot inside `vidette serve` (docs/telegram.md, ADR-0013).

    event.confirmed ─▶ routing (level's wake rule, face check, quiet hours)
                          ├─ alert ─▶ every recipient at once: the text with buttons (a
                          │           few hundred bytes: it arrives within seconds whatever
                          │           the uplink does), then off the alert path, as
                          │           replies: the best frame, then the other frames with
                          │           the clip; in the chat's alerts topic, once per event
                          │           and chat; one camera's alerts within `collapse` edit
                          │           the first
                          └─ digest ─▶ (nothing now: the hourly digest reads the database)

    getUpdates (long poll) ─▶ only `allowed_chats`
        /status /live /quiet /help    commands, answered where they were asked
        /chat                         who answers questions: Claude or the local model
                                      (ADR-0044), two buttons
        /label                        drafts reviewed one clip at a time (review.py)
        /test                         15 or 60 minutes when the household counts as
                                      strangers (vidette.testmode); its end said once
        🚨 the alarm                  under every alert and in /status: confirmed, the
                                      sirens and spotlights on until ⏹ (ADR-0047)
        button presses                👍 useful, 👎 not useful (one tap why), "Who is it?",
                                      ↩️ correct: the event's feedback and rating, a
                                      reviewed label in the clip's dataset, people confirm;
                                      the alert's text is edited (ADR-0033)
                                      Apply / Not needed under a proposed rule

Guards, as everywhere: nothing here can crash or stall the verdict worker. Failures become
rate-limited `telegram.*` system events (never with the token, never with names). An
event without a verdict never alerts; it is counted in the digest as "no verdict".

When Telegram cannot be reached (no connection, 429, 5xx: `TelegramError.transient`):
    an alert ─▶ its row stays, `data.pending` ─▶ sent when the poller hears Telegram
                again (or after a growing pause), marked late, for `late_alerts_for`;
                older ones: one line saying how many, the digest lists them
    an edit of an alert (collapse, the whole clip) ─▶ the same queue, redone then
    the evening digest ─▶ the day is marked `<day>:unsent` and tried again until
                `digest_until`; one that may have arrived is never sent twice
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from vidette import testmode
from vidette.alarm import Alarm, Outcome
from vidette.archive import status as archive_status
from vidette.archive.restore import Restorer, plain_error
from vidette.archive.target import ArchiveError
from vidette.assistant import choice as chat_choice
from vidette.assistant.agent import Assistant, clean_answer
from vidette.assistant.tools import Tools
from vidette.calibration.service import Calibrator, Change, safe_review
from vidette.clipfolder import clip_incident
from vidette.collect.collector import CollectHealth, collect_health
from vidette.core.config import (
    OTHER_SCENARIO,
    ClipFolderConfig,
    PolicyConfig,
    TelegramConfig,
    VidetteConfig,
    VlmBackend,
    Wake,
)
from vidette.core.events import EventState, InProcessEventBus, Subscription
from vidette.db import Database, EventRow, TelegramMessageRow
from vidette.ffmpeg import MediaToolError, probe
from vidette.label.feedback import (
    ClipNotReadyError,
    FeedbackError,
    LiveVerdict,
    Recorded,
    record,
    restore,
)
from vidette.linked import (
    MOSAIC_DIR,
    ArchiveSource,
    FromArchive,
    describe,
    find_linked,
    fit,
    mosaic,
)
from vidette.people import decisions
from vidette.people.decisions import FaceContext, IdentityChoice
from vidette.people.engine import FaceEngine
from vidette.people.identities import IdentityError, IdentityStore, SightingContext
from vidette.people.recurrence import was_raised
from vidette.people.report import STRANGER, PeopleReport
from vidette.people.store import PeopleStore, StoreError
from vidette.preferences import metrics as usefulness
from vidette.preferences.guard import digest_bound
from vidette.preferences.memory import PreferenceMemory
from vidette.preferences.ratings import correctness
from vidette.telegram import i18n, reasons
from vidette.telegram import text as say
from vidette.telegram.api import TelegramApi, TelegramError, Upload
from vidette.telegram.excerpt import EXCERPTS, Excerpt, excerpt
from vidette.telegram.i18n import t
from vidette.telegram.links import public_base
from vidette.telegram.review import COMMAND_WORDS as LABEL_WORDS
from vidette.telegram.review import GO as REVIEW_GO
from vidette.telegram.review import PREFIX as REVIEW_PREFIX
from vidette.telegram.review import LabelReview
from vidette.telegram.routing import (
    alerting_verdict,
    decide,
    known_only,
    level_rank,
    said,
    unsure_words,
)
from vidette.telegram.suggestions import PREFIX as SUGGESTION_PREFIX
from vidette.telegram.suggestions import SuggestionDesk
from vidette.vacation import set_vacation, vacation_path
from vidette.verdicts import compare
from vidette.verdicts.frames import spread
from vidette.vlm.budget import MetaLedger, UsageLedger
from vidette.vlm.endpoint import VlmEndpoint, VlmUnavailableError, endpoint_for
from vidette.vlm.gate import SlotGate
from vidette.vlm.softcap import CloudSwitch, OverCap, SwitchedLedger, hhmm

if TYPE_CHECKING:
    from vidette.incident.service import IncidentService

logger = logging.getLogger(__name__)

EmitCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
OFFSET_KEY = "telegram.offset"
QUIET_KEY = "telegram.quiet_until:{chat}"
DIGEST_DAY_KEY = "telegram.digest_day:{chat}"  # the day the evening digest went out
DIGEST_UNSENT = ":unsent"  # after the day: Telegram never got that digest, it may go again
DIGEST_RETRY_S = (30.0, 600.0)  # a digest Telegram did not take: first pause, longest pause
RESEND_RETRY_S = (30.0, 300.0)  # the same for alerts waiting in the queue
_REDO_RANK = {"edit": 0, "refresh": 1, "send": 2}  # what waits in the queue: more covers less
COMMAND_MAX_AGE_S = 600.0  # commands sent while the bot was down longer ago are ignored
WAIT_SAY_S = 4.0  # a question not answered within this long gets "looking…" first
ALERT_TOPIC = "event.confirmed"
UPLOAD_MAX_MB = 49.0  # Telegram takes a bot's video up to 50 MB: the cap without a link
INCIDENT_WAIT_S = 8.0  # the alert waits this long for its links to other cameras, no more
LINKED_MEDIA = 2  # the same person's other clips sent under an alert, at most
COLLAPSED_MEDIA = 2  # later acts of a visit sent with their clip under its alert, at most
REFRESH_TOPICS = frozenset({"event.updated", "event.dismissed"})  # the whole clip, judged
EARLY_MARK = ".early"  # a clip path inside a dataset's early windows
MAX_RESTORED = 4  # clips of one camera read back from the archive for one window
MAX_DIGEST_EVENTS = 5000
_FAILURE_EMIT_EVERY = 10
# `cmd.<name>`
COMMANDS = ("status", "live", "quiet", "test", "tuning", "label", "vacation", "chat", "help")
CHAT_WORDS = frozenset({"chat", "чат"})  # /chat, and typed in Russian
CHAT_WHY = frozenset({"off", "budget", "auth", "unavailable"})  # `chat.why.<kind>`
VACATION_WORDS = frozenset({"vacation", "отпуск"})  # /vacation, and typed in Russian
VACATION_ON_WORDS = frozenset({"on", "вкл", "да"})
QUIET_OFF_WORDS = frozenset({"off", "stop", "выкл", "стоп"})  # /quiet off, in any language
TEST_END_SAY_S = 3600.0  # a test that ended while the service was down: said this late at most
ALARM_TICK_S = 10.0  # while the alarm is on, its timers are looked at this often
ALARM_MESSAGES_KEPT = 20  # messages with ⏹ per chat edited when the alarm goes off
UNJUDGED_REASONS = (  # what a verdict's summary says → `unjudged.<key>` in the catalog
    ("context size", "context"),
    ("timeout", "timeout"),
    ("network", "network"),
    ("budget", "budget"),
    ("auth", "auth"),
    ("rate_limited", "rate_limited"),
    ("server", "server"),
    ("not_found", "not_found"),
    ("bad_answer", "bad_answer"),
    ("unsure", "unsure"),
    ("no frames", "no_frames"),
    ("switched off", "off"),
)
# Who sent an alert to the digest (`intent.lowered.by`) → what a test's note and the
# digest say; a learned preference otherwise (ADR-0033, ADR-0037)
WHY_LOWERED = {"rule": "why.rule", "household": "why.household"}
DIGEST_LOWERED = {"rule": "digest.ruled", "household": "digest.household"}


def _test_keyboard(*actions: str) -> dict[str, Any]:
    """Test mode's buttons in one row: "15", "60" (minutes from now) and "stop"."""
    return {
        "inline_keyboard": [
            [{"text": t(f"kb.test_{action}"), "callback_data": f"tm:{action}"}
             for action in actions]
        ]
    }  # fmt: skip


def _cloud_keyboard(*actions: str) -> dict[str, Any]:
    """The paid model's buttons in one row: go (keep it on), off, on."""
    return {
        "inline_keyboard": [
            [{"text": t(f"kb.cloud_{action}"), "callback_data": f"b:{action}"}
             for action in actions]
        ]
    }  # fmt: skip


def judged_frames(row: EventRow) -> list[Path]:
    """The frames the judge saw for this event (`intent.frames`) that are still on disk."""
    listed = (row.intent or {}).get("frames")
    if not isinstance(listed, list):
        return []
    paths = [f.get("path") for f in listed if isinstance(f, Mapping)]
    return [Path(path) for path in paths if isinstance(path, str) and Path(path).is_file()]


def subject_frames(row: EventRow) -> list[Path]:
    """The frames chosen for the alert's album (`intent.album`, ADR-0017) still on disk."""
    listed = (row.intent or {}).get("album")
    if not isinstance(listed, list):
        return []
    paths = [f.get("path") for f in listed if isinstance(f, Mapping)]
    return [Path(path) for path in paths if isinstance(path, str) and Path(path).is_file()]


def _verdict_at(row: EventRow) -> float | None:
    """When the judge finished with the event (`intent.timeline.judge_finished`)."""
    timeline = (row.intent or {}).get("timeline")
    value = timeline.get("judge_finished") if isinstance(timeline, Mapping) else None
    return float(value) if isinstance(value, int | float) else None


def _midnight(now: float) -> float:
    """Local midnight before `now`, as epoch seconds."""
    return (
        datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )


def unjudged_reason(summary: str | None) -> str:
    if not summary:
        return t("unjudged.queue")
    lowered = summary.lower()
    for found, key in UNJUDGED_REASONS:
        if found in lowered:
            return t(f"unjudged.{key}")
    return t("unjudged.none")


@dataclass
class TelegramStatus:
    alerts_sent: int = 0
    collapsed: int = 0
    digests_sent: int = 0
    answers: int = 0
    failures: int = 0
    last_error: str | None = None
    polling: bool = False


class TelegramService:
    def __init__(
        self,
        config: VidetteConfig,
        db: Database,
        bus: InProcessEventBus,
        *,
        emit: EmitCallback,
        api: TelegramApi | None = None,
        people_store: PeopleStore | None = None,
        face_engine: FaceEngine | None = None,
        identities: IdentityStore | None = None,
        judge_status: Callable[[], Awaitable[str]] | None = None,
        assistant: Assistant | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        gate_for: Callable[[VlmEndpoint], SlotGate] | None = None,
        calibration: Calibrator | None = None,
        incidents: IncidentService | None = None,
        cloud: CloudSwitch | None = None,
        preferences: PreferenceMemory | None = None,
        config_path: Path | None = None,
        test_mode: testmode.TestMode | None = None,
        ledger: UsageLedger | None = None,
        alarm: Alarm | None = None,
    ) -> None:
        telegram = config.notifications.telegram
        if telegram is None:
            raise ValueError("notifications.telegram is not configured")
        self.config = config
        self.tg: TelegramConfig = telegram
        self.alarm = alarm  # the cameras' sirens and spotlights (ADR-0047)
        i18n.use(telegram.language)  # every phrase the bot sends, from here on
        self.db = db
        self.bus = bus
        self._emit = emit
        self.api = api or TelegramApi(telegram.token.get_secret_value(), base_url=telegram.api_url)
        self._people_store = people_store
        self._face_engine = face_engine
        self.calibration = calibration  # 👍/👎 change who is woken (ADR-0020)
        if calibration is not None:
            calibration.announce = self.announce_calibration
        self.cloud = cloud  # the paid model's daily cap as a question (ADR-0028)
        if cloud is not None and config.asks_over_budget:
            cloud.ask = self.ask_over_cap
        self._identities = identities
        # `/test`: the household counts as strangers for a while (shared with the worker)
        self.test_mode = test_mode if test_mode is not None else testmode.TestMode(db, clock=clock)
        self._test_changed = asyncio.Event()  # started or stopped: the end is due anew
        self._incidents = incidents  # the other cameras' events linked to an alert
        # name prompts waiting for a reply: (chat, prompt message id) → (alert row, face,
        # status). In memory: after a restart the person taps the button again.
        self._prompts: dict[tuple[int, int], tuple[int, int, str]] = {}
        self._judge_status = judge_status
        self._clock = clock
        self._sleep = sleep
        self._subscription: Subscription | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._send_lock = asyncio.Lock()  # alerts one at a time: collapsing needs order
        self._work: set[asyncio.Task[None]] = set()  # slow answers in flight
        self._media_tasks: dict[int, asyncio.Task[None]] = {}  # alert row → its media step
        self._excerpts: dict[str, asyncio.Future[Excerpt | None]] = {}  # event:clip → its cut
        self._fits: dict[str, asyncio.Future[Path | None]] = {}  # event:clip → a copy that fits
        # clips gone from here read back from the archive on demand (ADR-0040)
        archive = config.archive
        self.restorer: Restorer | None = (
            Restorer(config, clock=clock) if archive.enabled and archive.target else None
        )
        self._asking: tuple[int, int | None, int | None] | None = None  # chat, thread, asked
        self._question_lock = asyncio.Lock()  # one question at a time, any chat
        self._asking_chat: int | None = None  # whose question is being answered
        self._assistant: Assistant | None = assistant
        self._online = asyncio.Event()  # cleared while the poller cannot reach Telegram
        self._online.set()
        self._queued = asyncio.Event()  # something was put in the resend queue
        self._kept = 0  # how many sends and edits went to the queue since the start
        self._dropped: dict[int, list[float]] = {}  # chat → when its too-late alerts were due
        if assistant is None and config.assistant.enabled:
            tools = Tools(
                config, db, identities=identities, camera_name=self.camera_name,
                names=telegram.names, mark=self._mark_from_question,
                digest=self._digest_for_question, clock=clock,
                archive=self._archive_for_question,
            )  # fmt: skip
            if ledger is None:  # the server passes its own; one ledger, one day's spend
                ledger = MetaLedger(db) if cloud is None else SwitchedLedger(MetaLedger(db), cloud)
            self._assistant = Assistant(
                config, tools, ledger=ledger, clock=clock, gate_for=gate_for, store=db,
                switch=cloud,
            )  # fmt: skip
        self.status = TelegramStatus()
        self.review = LabelReview(
            config, db, self.api, clock=clock, camera_name=self.camera_name,
            thread_for=self._thread, failed=self._failed, sleep=sleep,
            spawn=self._background,
        )  # fmt: skip
        # what the household finds useful (ADR-0033): examples for the judges, and rules
        # proposed in the bot, applied only on a tap
        self.preferences = preferences
        self.suggestions = SuggestionDesk(
            config, db, self.api, clock=clock, thread_for=self._thread,
            camera_name=self.camera_name,
            scenario_title=lambda policy, scenario: self._scenario_title(
                self._policy(policy), scenario
            ),
            emit=emit, config_path=config_path, preferences=preferences,
        )  # fmt: skip

    # --- lifecycle ---------------------------------------------------------------------

    def start(self) -> None:
        if self._tasks:
            return
        self._subscription = self.bus.subscribe("event.*")
        self._tasks = [
            asyncio.create_task(self._alerts(self._subscription), name="telegram:alerts"),
            asyncio.create_task(self._poll(), name="telegram:poll"),
            asyncio.create_task(self._digests(), name="telegram:digest"),
            asyncio.create_task(self._resend(), name="telegram:resend"),
            asyncio.create_task(self.review.offer_loop(), name="telegram:review-offer"),
            asyncio.create_task(self._test_mode_loop(), name="telegram:test-mode"),
        ]
        if self.alarm is not None:
            self._tasks.append(asyncio.create_task(self._alarm_loop(), name="telegram:alarm"))

    async def stop(self) -> None:
        tasks, self._tasks = [*self._tasks, *self._work], []
        if self._subscription is not None:
            self._subscription.close()
            self._subscription = None
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self.api.aclose()
        if self._assistant is not None:
            await self._assistant.aclose()

    async def _failed(self, what: str, exc: BaseException) -> None:
        self.status.failures += 1
        self.status.last_error = f"{what}: {exc}"[:300]
        logger.warning("telegram %s failed: %s", what, exc)
        if self.status.failures == 1 or self.status.failures % _FAILURE_EMIT_EVERY == 0:
            with contextlib.suppress(Exception):
                await self._emit(
                    "telegram.failed",
                    {"what": what, "error": str(exc)[:300], "count": self.status.failures},
                )

    async def _pause(self, seconds: float) -> None:
        """Wait `seconds` before trying Telegram again; while the poller cannot reach it,
        only until it can (whichever comes first)."""
        if self._online.is_set():
            await self._sleep(seconds)
            return
        sleeper = asyncio.ensure_future(self._sleep(seconds))
        online = asyncio.ensure_future(self._online.wait())
        try:
            await asyncio.wait({sleeper, online}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (sleeper, online):
                task.cancel()

    def _may_wait(self, test: bool = False) -> bool:
        """Whether what Telegram could not take waits in the queue (`late_alerts_for`)."""
        return not test and self.tg.seconds("late_alerts_for") > 0

    async def _keep(self, row_id: int, what: str, exc: TelegramError) -> None:
        """Telegram could not take an edit of an alert (`edit`: render it again; `refresh`:
        the whole clip's verdict): redo it when it answers again. What already waits and
        does more stays: a send renders everything, a refresh renders too."""
        message = await self.db.get_telegram_message(row_id)
        if message is None:
            return
        data = dict(message.data)
        waiting = data.get("pending")
        before = waiting.get("what") if isinstance(waiting, Mapping) else None
        if _REDO_RANK.get(str(before), -1) < _REDO_RANK[what]:
            data["pending"] = {"what": what, "at": self._clock()}
            await self.db.update_telegram_message(row_id, data=data)
        self._kept += 1
        self._queued.set()
        await self._failed(f"{what} (kept to redo)", exc)

    # --- settings and small lookups ------------------------------------------------------

    def camera_name(self, camera: str) -> str:
        return self.tg.camera_names.get(camera, camera)

    def _thread(self, chat: int, kind: str) -> int | None:
        topic = self.tg.topics.get(chat)
        return None if topic is None else getattr(topic, kind)

    def _policy(self, name: str | None) -> PolicyConfig | None:
        return next((p for p in self.config.policies if p.name == name), None)

    async def quiet_until(self, chat: int) -> float | None:
        raw = await self.db.get_meta(QUIET_KEY.format(chat=chat))
        try:
            return None if raw is None else float(raw)
        except ValueError:
            return None

    def _level_title(self, policy: PolicyConfig | None, level: str | None) -> str:
        if policy is None or not policy.levels:
            return t("level.by_policy")
        if level is None:
            return t("level.none")
        config = policy.levels.get(level)
        return (config.title if config and config.title else level) or level

    def _scenario_title(self, policy: PolicyConfig | None, scenario: str | None) -> str:
        if not scenario:
            return t("scenario.quiet")
        if scenario == OTHER_SCENARIO:
            return t("scenario.other")
        if policy is not None:
            found = policy.scenario_configs().get(scenario)
            if found is not None and found.title:
                return found.title
        return scenario.replace("_", " ")

    # --- alerts ------------------------------------------------------------------------

    async def _alerts(self, subscription: Subscription) -> None:
        while True:
            topic, payload = await subscription.get()
            event_id = payload.get("id")
            if not isinstance(event_id, str) or topic not in REFRESH_TOPICS | {ALERT_TOPIC}:
                continue
            try:
                row = await self.db.get_event(event_id)
                if row is None:
                    continue
                if topic == ALERT_TOPIC:
                    await self.notify_event(row)
                elif payload.get("second_opinion"):
                    await self.refresh_opinions(row)
                else:
                    await self.refresh_event(row)
            except Exception as exc:  # the loop survives anything
                await self._failed("alert", exc)

    async def refresh_event(self, row: EventRow) -> None:
        """The whole clip was judged after an early alert: edit that alert to the final
        verdict, attach the clip, and buzz once more only when the level went up."""
        async with self._send_lock:
            for message in await self.db.telegram_alerts_for_event(row.id):
                if message.chat_id not in self.tg.recipient_chats:
                    continue
                await self._refresh_or_keep(message, row)

    async def refresh_opinions(self, row: EventRow) -> None:
        """The local model's opinion came after the alert (ADR-0027): redraw the alert's
        text; buzz once more only when it raised the level."""
        async with self._send_lock:
            for message in await self.db.telegram_alerts_for_event(row.id):
                if (
                    message.chat_id not in self.tg.recipient_chats
                    or message.kind != "alert"
                    or message.message_id is None
                ):
                    continue
                try:
                    await self._render(message.id, keyboard="main")
                    await self._upgrade(message, row)
                except Exception as exc:
                    await self._failed("refresh", exc)

    async def _upgrade(self, target: TelegramMessageRow, row: EventRow) -> None:
        """One more message that buzzes when the event's level went above the one the
        alert was sent at."""
        verdict = alerting_verdict(row.intent, row.policy)
        policy = self._policy(row.policy or verdict.get("policy"))
        rank = level_rank(policy, verdict.get("level"))
        data = dict((await self.db.get_telegram_message(target.id) or target).data)
        if row.state != EventState.confirmed.value or rank >= int(data.get("rank", 99)):
            return
        assert target.message_id is not None
        facts = self._facts(row, verdict, policy)
        sent = await self.api.send_message(
            target.chat_id,
            say.upgrade_text(facts, now=self._clock()),
            thread_id=target.thread_id,
            reply_to=target.message_id,
        )
        await self.db.insert_telegram_message(
            target.chat_id, "upgrade", thread_id=target.thread_id,
            message_id=int(sent["message_id"]), event_id=row.id, camera=row.camera,
            level=verdict.get("level"), data={"into": target.id},
        )  # fmt: skip
        data["rank"] = rank
        await self.db.update_telegram_message(target.id, data=data)

    async def _refresh_or_keep(self, message: TelegramMessageRow, row: EventRow) -> None:
        try:
            await self._refresh_one(message, row)
        except Exception as exc:
            if isinstance(exc, TelegramError) and exc.transient and self._may_wait():
                await self._keep(message.id, "refresh", exc)  # redone when Telegram answers
            else:
                await self._failed("refresh", exc)

    async def _refresh_one(self, message: TelegramMessageRow, row: EventRow) -> None:
        target = message
        if message.kind == "collapsed":
            into = message.data.get("into")
            found = await self.db.get_telegram_message(into) if isinstance(into, int) else None
            if found is None:
                return
            target = found
        if target.message_id is None:
            return
        data = dict(target.data)
        if message.kind == "alert":
            if row.state != EventState.confirmed.value:
                data["note"] = t("note.clip_not_alert")
            elif "final" in (row.intent or {}):  # the clip got no verdict
                data["note"] = t("note.clip_unjudged")
            else:
                data["note"] = t("note.clip_refined")
            if not data.get("clip_attached"):
                await self._attach_clip(target, row, data)
            data["updated_at"] = self._clock()
            await self.db.update_telegram_message(target.id, data=data)
            await self._label_pending(target, row)  # an answer to the early alert, if any
            await self._render(target.id, keyboard="main")
        await self._upgrade(target, row)

    async def _attach_clip(
        self, message: TelegramMessageRow, row: EventRow, data: dict[str, Any]
    ) -> None:
        """The whole clip under an early alert: the album's last item becomes the clip,
        or the clip answers the alert when there is no album. Too big: a link. While the
        alert's own media are still going out, nothing: that step attaches it."""
        clip = Path(row.clip_path) if row.clip_path else None
        if clip is None or not clip.is_file() or EARLY_MARK in clip.parts:
            return
        if data.get("media") == "pending":
            return
        cut = await self._excerpt(row, clip)
        sending = cut.path if cut is not None else clip
        size_mb = sending.stat().st_size / 1_000_000
        link = self._clip_link(row.id)
        fitted = await self._sendable(sending, row.id, link)
        if fitted is None:
            data["video_note"] = t("video.too_big_whole", mb=f"{size_mb:.0f}") + (
                f'<a href="{link}">{t("video.watch_home")}</a>' if link else t("video.watch_app")
            )
            data["clip_attached"] = True
            return
        sending = fitted
        upload = (sending.name, await asyncio.to_thread(sending.read_bytes), "video/mp4")
        album = [m for m in data.get("album") or [] if isinstance(m, int)]
        assert message.message_id is not None
        if album:
            await self.api.edit_message_media(message.chat_id, album[-1], "video", upload)
        else:
            await self.api.send_reply_file(
                message.chat_id, "video", upload, reply_to=message.message_id,
                thread_id=message.thread_id,
            )  # fmt: skip
        data["clip_attached"] = True
        if cut is not None:
            data["excerpt"] = cut.record()

    async def _excerpt(self, row: EventRow, clip: Path | None) -> Excerpt | None:
        """The part of `clip` the alert is about (vidette.telegram.excerpt), cut once and
        shared by every recipient; None (the whole clip goes) when it is short enough,
        cutting is off, or the cut failed (logged)."""
        if clip is None or not clip.is_file():
            return None
        key = f"{row.id}:{clip}"
        work = self._excerpts.get(key)
        if work is None:
            work = asyncio.ensure_future(
                excerpt(row, clip, self.config.storage.media_dir / EXCERPTS,
                        pad=self.tg.seconds("clip_pad"), longest=self.tg.seconds("clip_max"))
            )  # fmt: skip
            self._excerpts[key] = work
            for old in list(self._excerpts)[:-32]:  # the last few alerts only
                if self._excerpts[old].done():
                    del self._excerpts[old]
        try:
            return await asyncio.shield(work)
        except (MediaToolError, OSError) as exc:
            logger.warning("excerpt of %s failed, the whole clip goes: %s", row.id, exc)
            return None

    async def send_whole_clip(self, message: TelegramMessageRow) -> None:
        """The whole recording under an alert that went with an excerpt (the 🎞 button):
        as a reply when it fits, else the link or a pointer to the web app. A clip no
        longer here is read back from the archive (ADR-0040), saying so while it waits."""
        event = await self.db.get_event(message.event_id) if message.event_id else None
        clip = Path(event.clip_path) if event is not None and event.clip_path else None
        assert message.message_id is not None
        restored = False
        if event is not None and clip is not None and not clip.is_file():
            back, said = await self._from_archive(
                event.camera, clip, message.chat_id, message.thread_id, message.message_id
            )
            if said:
                return
            clip, restored = back or clip, back is not None
        if event is None or clip is None or not clip.is_file():
            await self.api.send_message(
                message.chat_id, t("video.whole_gone"), thread_id=message.thread_id,
                reply_to=message.message_id,
            )  # fmt: skip
            return
        await self.api.send_chat_action(
            message.chat_id, "upload_video", thread_id=message.thread_id
        )
        size_mb = clip.stat().st_size / 1_000_000
        link = None if restored else self._clip_link(event.id)  # the link serves it from here
        fitted = await self._sendable(clip, event.id, link)
        if fitted is None:
            note = t("video.too_big_whole", mb=f"{size_mb:.0f}") + (
                f'<a href="{link}">{t("video.watch_home")}</a>' if link else t("video.watch_app")
            )
            await self.api.send_message(
                message.chat_id, note, thread_id=message.thread_id, reply_to=message.message_id
            )
            return
        upload = (clip.name, await asyncio.to_thread(fitted.read_bytes), "video/mp4")
        await self.api.send_reply_file(
            message.chat_id, "video", upload, reply_to=message.message_id,
            thread_id=message.thread_id,
        )  # fmt: skip

    async def _from_archive(
        self, camera: str, clip: Path, chat: int, thread: int | None, reply_to: int | None
    ) -> tuple[Path | None, bool]:
        """`clip`, gone from here, read back from the archive (ADR-0040): (its restored
        video, False); (None, False) when the archive does not hold it; (None, True) when
        it does but could not be read back, which has been said in the chat."""
        if self.restorer is None:
            return None, False
        restorer = self.restorer
        dataset = clip.parent.parent  # <dataset>/clips/<id>.mp4 or <dataset>/.early/<id>.mp4
        clip_id = clip.name.split(".", 1)[0]
        cached = await asyncio.to_thread(restorer.cached, camera, clip_id)
        if cached is not None:
            return cached, False
        try:
            copy = await asyncio.to_thread(restorer.copy_of, dataset, clip_id)
        except ArchiveError:
            copy = None
        if copy is None:
            return None, False
        with contextlib.suppress(TelegramError):
            await self.api.send_message(
                chat, t("archive.fetching"), thread_id=thread, reply_to=reply_to, silent=True
            )
        try:
            path = await asyncio.to_thread(restorer.fetch, camera, clip_id, dataset=dataset)
        except ArchiveError as exc:
            target = restorer.target() if restorer.enabled else None
            logger.warning("archive: %s/%s not read back: %s", camera, clip_id, exc)
            await self.api.send_message(
                chat, t("archive.unreachable", what=escape(plain_error(exc, target))),
                thread_id=thread, reply_to=reply_to,
            )  # fmt: skip
            return None, True
        logger.info("archive: %s/%s read back for the chat", camera, clip_id)
        return path, False

    def _archive_source(
        self, chat: int, thread: int | None, reply_to: int | None
    ) -> ArchiveSource | None:
        """For the other cameras and videos asked for in words (ADR-0040): the clips of a
        window that are only in the archive, read back, with one line in the chat before
        the first one has to come over the network."""
        if self.restorer is None:
            return None
        restorer = self.restorer
        said = [False]

        async def source(
            folder: ClipFolderConfig, start: float, end: float, lag: float
        ) -> FromArchive:
            try:
                ids = await asyncio.to_thread(
                    restorer.archived_between, folder, start, end, lag_s=lag
                )
            except (ArchiveError, OSError) as exc:
                return FromArchive([], plain_error(exc))
            back = FromArchive()
            for clip_id in ids[:MAX_RESTORED]:
                cached = await asyncio.to_thread(restorer.cached, folder.camera, clip_id)
                if cached is None and not said[0]:
                    said[0] = True
                    with contextlib.suppress(TelegramError):
                        await self.api.send_message(
                            chat, t("archive.fetching_many"), thread_id=thread,
                            reply_to=reply_to, silent=True,
                        )  # fmt: skip
                try:
                    if cached is None:
                        cached = await asyncio.to_thread(
                            restorer.fetch, folder.camera, clip_id, dataset=folder.path.expanduser()
                        )
                    back.paths.append(cached)
                except ArchiveError as exc:
                    logger.warning("archive: %s/%s not read back: %s", folder.camera, clip_id, exc)
                    back.error = plain_error(exc, restorer.target())
                    break
            return back

        return source

    def _archive_for_question(self) -> ArchiveSource | None:
        """The archive for the question being answered (its chat), or None."""
        if self._asking is None:
            return None
        chat, thread, asked = self._asking
        return self._archive_source(chat, thread, asked)

    def _clip_link(self, event_id: str) -> str | None:
        """The clip's address for a phone, only from a base URL a phone can open (never
        the bind address or a home network one: `links.public_base`); None otherwise."""
        base = public_base(self.tg.clip_url, self.config.server.base_url)
        return f"{base}/api/v1/events/{event_id}/clip.mp4" if base else None

    def _video_cap(self, link: str | None) -> float:
        """The biggest clip sent as a file: `max_video_mb` when a bigger one can be
        linked, else as big as Telegram takes (a link nobody can open is no help)."""
        return self.tg.max_video_mb if link else max(self.tg.max_video_mb, UPLOAD_MAX_MB)

    async def _sendable(self, video: Path, event_id: str, link: str | None) -> Path | None:
        """`video` itself when it is within the cap; a copy encoded again to fit Telegram
        (vidette.linked.fit) when it is bigger and no link a phone can open exists (owner,
        TG 8371: a 56 MB clip came as a note with nothing to open); None when it is
        to be linked or the copy failed (logged), and the caller sends the note."""
        size_mb = video.stat().st_size / 1_000_000
        if size_mb <= self._video_cap(link):
            return video
        if link:
            return None
        key = f"{event_id}:{video}"
        work = self._fits.get(key)
        if work is None:
            work = asyncio.ensure_future(self._fit_copy(video, event_id))
            self._fits[key] = work
            for old in list(self._fits)[:-16]:  # the last few clips only
                if self._fits[old].done():
                    del self._fits[old]
        return await asyncio.shield(work)

    async def _fit_copy(self, video: Path, event_id: str) -> Path | None:
        folder = self.config.storage.media_dir / MOSAIC_DIR  # removed a day later, like mosaics
        out = folder / f"{event_id}-{video.stem}-fit.mp4"
        try:
            if out.is_file() and out.stat().st_size / 1_000_000 <= UPLOAD_MAX_MB:
                return out
            folder.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(shutil.copyfile, video, out)
            info = await probe(out)
            await fit(out, UPLOAD_MAX_MB, info.duration_s)
            return out
        except (MediaToolError, OSError) as exc:
            out.unlink(missing_ok=True)
            logger.warning("could not fit %s for Telegram, the note goes: %s", video.name, exc)
            return None

    async def notify_event(self, row: EventRow, *, test: bool = False) -> list[TelegramMessageRow]:
        """Alert every recipient the routing says to wake. With `test`, every recipient
        gets it in the alerts topic, marked as a test, whatever the routing says."""
        alert = row.state == EventState.confirmed.value
        if alert and self._incidents is not None:
            row = await self._with_incident(row)
        verdict = alerting_verdict(row.intent, row.policy)
        policy = self._policy(row.policy or verdict.get("policy"))
        wake = policy.wake_for(verdict.get("label")) if policy is not None else Wake.unless_quiet
        people = testmode.alerting_people(row.intent)  # a test: the household as strangers
        persons = verdict.get("persons") if isinstance(verdict.get("persons"), int) else None
        calibrated = say.calibrated(row.intent)
        lowered = digest_bound(row.intent)
        targets: list[tuple[int, str | None]] = []
        for chat in self.tg.recipient_chats:
            quiet_until = await self.quiet_until(chat)
            quiet = quiet_until is not None and quiet_until > self._clock()
            route = decide(wake, people, persons, quiet=quiet) if alert else "digest"
            if route == "alert" and calibrated is not None:
                route = "digest"  # a step of calibration (ADR-0020); the digest lists it
            if route == "alert" and lowered is not None:
                route = "digest"  # only the household (ADR-0037), a rule or a preference
            note = None
            if test and route != "alert":
                note = self._why_digest(alert, wake, people, persons, quiet, verdict)
                if alert and calibrated is not None and note == t("why.plain"):
                    note = t("why.calibrated")
                elif alert and lowered is not None and note == t("why.plain"):
                    note = t(WHY_LOWERED.get(str(lowered.get("by")), "why.lowered"))
            elif route != "alert":
                continue
            targets.append((chat, note))
        if not targets:
            return []
        async with self._send_lock:  # only the texts: the media go out after, unlocked
            results = await asyncio.gather(
                *(
                    self._alert(chat, row, verdict, policy, test=test, note=note)
                    for chat, note in targets
                ),
                return_exceptions=True,
            )
        sent: list[TelegramMessageRow] = []
        for result in results:
            if isinstance(result, BaseException):
                await self._failed("alert", result)
            elif result is not None:
                sent.append(result)
        return sent

    async def _with_incident(self, row: EventRow) -> EventRow:
        """The alert with its links to the other cameras (ADR-0022) when they are ready
        within INCIDENT_WAIT_S; otherwise as it is, and once they are, the alert's text is
        edited and the same person's frame and clip follow (the model's second opinion,
        ADR-0023, takes longer than the alert may wait)."""
        assert self._incidents is not None
        work = asyncio.ensure_future(self._incidents.for_alert(row))
        done, _pending = await asyncio.wait({work}, timeout=INCIDENT_WAIT_S)
        if not done:

            async def later() -> None:
                await work
                fresh = await self.db.get_event(row.id) or row
                for message in await self.db.telegram_alerts_for_event(row.id):
                    if message.kind == "alert" and message.message_id is not None:
                        with contextlib.suppress(TelegramError):
                            await self._render(message.id, keyboard="main")
                        try:
                            await self._send_linked(message, fresh)
                        except (TelegramError, OSError) as exc:
                            await self._failed("linked media", exc)

            self._spawn(later(), "incident links")
            return row
        if work.exception() is not None:
            await self._failed("incident links", work.exception() or Exception())
        return await self.db.get_event(row.id) or row

    @staticmethod
    def _why_digest(
        alert: bool,
        wake: Wake,
        people: Mapping[str, Any] | None,
        persons: int | None,
        quiet: bool,
        verdict: Mapping[str, Any],
    ) -> str:
        if not alert:
            if verdict.get("abstained"):
                return t("why.no_verdict")
            return t("why.not_alert")
        if quiet and wake is not Wake.always:
            return t("why.quiet")
        if wake is Wake.unless_known and known_only(people, persons):
            return t("why.known")
        return t("why.plain")

    def _facts(
        self,
        row: EventRow,
        verdict: Mapping[str, Any],
        policy: PolicyConfig | None,
        data: Mapping[str, Any] | None = None,
    ) -> say.AlertFacts:
        data = data or {}
        people = (row.intent or {}).get("people")
        persons = verdict.get("persons") if isinstance(verdict.get("persons"), int) else None
        description = said(verdict)  # the judge's words; never an error or abstain reason
        if verdict.get("abstained") or not verdict:
            description = t("alert.no_verdict", why=unjudged_reason(row.summary))
            words = unsure_words(verdict)
            if words:
                description = t("alert.judge_unsure", why=words)
        return say.AlertFacts(
            camera=self.camera_name(row.camera),
            started_at=row.started_at,
            level_rank=level_rank(policy, verdict.get("level")),
            level_title=self._level_title(policy, verdict.get("level")),
            description=str(description) if description else None,
            who=say.who_line(
                people if isinstance(people, Mapping) else None,
                persons,
                names=self.tg.names,
                camera_name=self.camera_name,
            )
            + (t("who.raised") if was_raised(policy, verdict) else ""),
            alert=row.state == EventState.confirmed.value,
            test=bool(data.get("test")),
            test_mode=testmode.until(row.intent),
            note=data.get("note"),
            extra=tuple(data.get("extra") or ()),
            mark=self._mark(data),
            video_note=data.get("video_note"),
            stream_note=say.stream_note((row.intent or {}).get("stream")),
            late=float(data["late"]) if isinstance(data.get("late"), int | float) else None,
            incident=tuple(
                say.incident_lines(
                    (row.intent or {}).get("incident"),
                    camera_name=self.camera_name,
                    titles=lambda label: self._scenario_title(policy, label) if label else "",
                    now=self._clock(),
                    limit=2,
                    brief=True,
                )
            ),
            opinions=say.opinions_line(
                verdict.get("opinions"),
                cloud=self.cloud_name,
                title=lambda label: self._scenario_title(policy, label),
            ),
            vehicle=say.vehicle_line(
                self.vehicle_name(verdict.get("household_vehicle")),
                str(verdict.get("vehicle_rule") or "") or None,
            ),
            presence=say.presence_line((row.intent or {}).get("presence"), now=self._clock()),
        )

    @staticmethod
    def _mark(data: Mapping[str, Any]) -> str | None:
        """The line under a rated alert (ADR-0033), and when the label failed, that."""
        lines = []
        if say.rated(data):
            lines.append(say.rating_mark(data))
        elif data.get("mark"):
            lines.append(str(data["mark"]))
        if data.get("problem"):
            lines.append(f"<i>{t('alert.label_failed')}</i>")
        return "\n".join(lines) or None

    def vehicle_name(self, vehicle_id: object) -> str | None:
        """What the alert calls one of the household's vehicles (ADR-0032)."""
        if not isinstance(vehicle_id, str):
            return None
        vehicles = self.config.understanding.household.vehicles
        return next((v.name for v in vehicles if v.id == vehicle_id), None)

    @property
    def cloud_name(self) -> str:
        """What the alert calls the cloud judge: "Claude" for Anthropic's models."""
        cloud = self.config.understanding.vlm.cloud
        if cloud is not None and cloud.api == "anthropic":
            return "Claude"
        return t("opinion.cloud")

    async def judges_text(self) -> str | None:
        """The two judges' record for /status (ADR-0027): agreement over the last day
        and week, and the household's marks; None while nothing is compared."""
        now = self._clock()
        week = now - 7 * 86400.0
        rows = await self.db.events_with_opinions(since_ts=week)
        if not rows and self.config.understanding.judge.mode != "compare":
            return None
        windows = []
        for period, since in (("judges.day", now - 86400.0), ("judges.week", week)):
            counts = compare.pair_counts(r for r in rows if r.started_at > since)
            window = say.JudgesWindow(
                period=t(period), clips=counts.clips, agree=counts.agree,
                only_cloud=counts.only_cloud, only_local=counts.only_local,
                unpaired=counts.unpaired,
            )  # fmt: skip
            windows.append(window)
        split = compare.rating_split(self.config, rows, await self.db.telegram_answers(since=week))
        return say.judges_text(
            windows, cloud=self.cloud_name, rated=split.rated, cloud_right=split.cloud_right,
            local_right=split.local_right,
        )  # fmt: skip

    async def _alert(
        self,
        chat: int,
        row: EventRow,
        verdict: Mapping[str, Any],
        policy: PolicyConfig | None,
        *,
        test: bool,
        note: str | None,
    ) -> TelegramMessageRow | None:
        now = self._clock()
        rank = level_rank(policy, verdict.get("level"))
        if not test:
            since = now - self.tg.seconds("collapse")
            last = await self.db.last_telegram_alert(chat, row.camera, since=since, tests=False)
            if last is not None and last.event_id != row.id and last.data.get("rank", 99) <= rank:
                return await self._collapse(chat, last, row, verdict)
        thread = self._thread(chat, "alerts")
        data: dict[str, Any] = {"rank": rank, "test": test, "note": note}
        try:
            row_id = await self.db.insert_telegram_message(
                chat, "test" if test else "alert", thread_id=thread, event_id=row.id,
                camera=row.camera, level=verdict.get("level"), data=data,
            )  # fmt: skip
        except ValueError:
            return None  # this chat already has this event: one alert per event
        if (row.intent or {}).get("phase") == "early" and note is None:
            data["note"] = t("note.early")
        elif "final" in (row.intent or {}) and note is None:  # waited, the clip got no verdict
            data["note"] = t("note.clip_unjudged")
        if not await self._deliver(row_id, chat, thread, row, verdict, policy, data):
            return None
        return await self.db.get_telegram_message(row_id)

    async def _deliver(
        self,
        row_id: int,
        chat: int,
        thread: int | None,
        row: EventRow,
        verdict: Mapping[str, Any],
        policy: PolicyConfig | None,
        data: dict[str, Any],
    ) -> bool:
        """Send one alert row: the text with the buttons, at once. The best frame, the
        other frames and the clip follow as replies, off the alert path (`_send_media`):
        on 17.11 a slow uplink made one album with its clip take 430 s, and the text
        waited behind it for every recipient in turn. When Telegram could not take the
        text (`TelegramError.transient`), the row stays with `data.pending` and goes when
        Telegram answers again (`resend_pending`); any other failure deletes it, and the
        digest lists the event instead. True when it was sent."""
        may_wait = self._may_wait(bool(data.get("test")))
        started = self._clock()
        try:
            facts = self._facts(row, verdict, policy, data)
            sent = await self.api.send_message(
                chat,
                say.alert_text(facts, now=self._clock()),
                thread_id=thread,
                reply_markup=self._keyboard(row_id, row),
            )
        except Exception as exc:
            if isinstance(exc, TelegramError) and exc.transient and may_wait:
                data["pending"] = {"what": "send", "at": self._clock()}
                await self.db.update_telegram_message(row_id, data=data)
                self._kept += 1
                self._queued.set()
                await self._failed("alert (kept to send late)", exc)
                return False
            await self.db.delete_telegram_message(row_id)  # the digest will count it instead
            await self._failed("alert", exc)
            return False
        data.pop("pending", None)
        data["sent_at"] = self._clock()
        clip = row.clip_path or ""
        data["early"] = EARLY_MARK in Path(clip).parts
        data["clip_attached"] = False  # the media step attaches it
        data["media"] = "pending"
        data["timing"] = {"verdict": _verdict_at(row), "text_started": started,
                          "text": data["sent_at"]}  # fmt: skip
        await self.db.update_telegram_message(row_id, message_id=int(sent["message_id"]), data=data)
        self.status.alerts_sent += 1
        self._media_tasks[row_id] = self._spawn(self._send_media(row_id), "alert media")
        return True

    def _spawn(self, work: Awaitable[Any], what: str) -> asyncio.Task[None]:
        """`_background`, returning the task (the media of an alert can be awaited)."""

        async def run() -> None:
            try:
                await work
            except Exception as exc:
                await self._failed(what, exc)

        task = asyncio.create_task(run(), name=f"telegram:{what}")
        self._work.add(task)
        task.add_done_callback(self._work.discard)
        return task

    async def media_settled(self) -> None:
        """Wait until every alert's media went out or failed (tests, a clean stop)."""
        while self._media_tasks:
            tasks = list(self._media_tasks.values())
            self._media_tasks.clear()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _merge_data(self, row_id: int, **changes: Any) -> dict[str, Any] | None:
        """Set some keys of an alert row's data on its newest version (a button pressed
        while the media went out must not be undone by this step)."""
        fresh = await self.db.get_telegram_message(row_id)
        if fresh is None:
            return None
        data = dict(fresh.data)
        for key, value in changes.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        await self.db.update_telegram_message(row_id, data=data)
        return data

    async def _send_media(self, row_id: int) -> None:
        """After the text of an alert: the best frame as a reply, then the other frames
        with the clip as one album replying to the text. Each step is timed, and one line
        per alert and recipient says where the time went. A failure leaves the text as it
        is, with a note that the frames were not sent."""
        message = await self.db.get_telegram_message(row_id)
        if message is None or message.message_id is None or message.event_id is None:
            return
        event = await self.db.get_event(message.event_id)
        if event is None:
            return
        chat, thread, reply = message.chat_id, message.thread_id, message.message_id
        frames, clip = self._media_for(event)
        # the part of the clip the alert is about, cut while the first frame goes out
        cutting = asyncio.ensure_future(self._excerpt(event, clip)) if clip else None
        timing = dict(message.data.get("timing") or {})
        frame_id: int | None = None
        album: list[int] = []
        sent_clip: Path | None = None
        video_note: str | None = None
        failed: str | None = None
        cut: Excerpt | None = None
        try:
            if frames:
                upload = (frames[0].name, await asyncio.to_thread(frames[0].read_bytes),
                          "image/jpeg")  # fmt: skip
                one = await self.api.send_reply_file(
                    chat, "photo", upload, reply_to=reply, thread_id=thread
                )
                frame_id = int(one["message_id"])
                timing["frame"] = self._clock()
                await self._merge_data(row_id, frame=frame_id, timing=timing)
            media: list[dict[str, Any]] = []
            files: dict[str, Upload] = {}
            for index, frame in enumerate(frames[1:]):
                key = f"frame{index}"
                files[key] = (frame.name, await asyncio.to_thread(frame.read_bytes), "image/jpeg")
                media.append({"type": "photo", "media": f"attach://{key}"})
            if clip is not None:
                cut = await cutting if cutting is not None else None
                sending = cut.path if cut is not None else clip
                size_mb = sending.stat().st_size / 1_000_000
                link = self._clip_link(event.id)
                if size_mb <= self._video_cap(link):
                    files["clip"] = (sending.name, await asyncio.to_thread(sending.read_bytes),
                                     "video/mp4")  # fmt: skip
                    media.append(
                        {"type": "video", "media": "attach://clip", "supports_streaming": True}
                    )
                    sent_clip = clip
                else:
                    video_note = t("video.too_big", mb=f"{size_mb:.0f}") + (
                        f'<a href="{link}">{t("video.watch_home")}</a>'
                        if link
                        else t("video.watch_app")
                    )
            if len(media) == 1:
                key = next(iter(files))
                one = await self.api.send_reply_file(
                    chat, media[0]["type"], files[key], reply_to=reply, thread_id=thread
                )
                album = [int(one["message_id"])]
            elif media:
                group = await self.api.send_media_group(
                    chat, media, files, thread_id=thread, silent=True, reply_to=reply
                )
                album = [int(item["message_id"]) for item in group]
            timing["media"] = self._clock()
        except (TelegramError, OSError) as exc:
            failed = f"{type(exc).__name__}: {exc}"[:200]
            await self._failed("alert media", exc)
        if failed is None:
            try:
                await self._send_linked(message, event)
            except (TelegramError, OSError) as exc:
                await self._failed("linked media", exc)
        if cutting is not None and not cutting.done():
            cutting.cancel()
        early = EARLY_MARK in clip.parts if clip is not None else False
        data = await self._merge_data(
            row_id,
            album=album,
            frame=frame_id,
            timing=timing,
            media="failed" if failed else "sent",
            clip_attached=sent_clip is not None and not early,
            video_note=video_note,
            excerpt=cut.record() if cut is not None and sent_clip is not None else None,
        )
        if data is None:
            return
        self._log_timing(message, event, timing, failed)
        if failed is not None or video_note is not None or data.get("excerpt"):
            # a note to show, or the 🎞 button for the whole clip under an excerpt
            if failed is not None:
                await self._merge_data(
                    row_id, note=(data.get("note") or "") + t("alert.frames_failed")
                )
            with contextlib.suppress(TelegramError):
                await self._render(row_id, keyboard="main")
        fresh = await self.db.get_event(event.id)
        if (
            fresh is not None
            and fresh.state == EventState.confirmed.value
            and early
            and fresh.clip_path
            and EARLY_MARK not in Path(fresh.clip_path).parts
        ):  # the whole clip arrived while the early one went out: it takes its place
            latest = await self.db.get_telegram_message(row_id)
            if latest is not None and not latest.data.get("clip_attached"):
                updated = dict(latest.data)
                await self._attach_clip(latest, fresh, updated)
                await self._merge_data(row_id, clip_attached=updated.get("clip_attached"),
                                       video_note=updated.get("video_note"),
                                       excerpt=updated.get("excerpt"))  # fmt: skip
                if updated.get("excerpt") or updated.get("video_note"):
                    with contextlib.suppress(TelegramError):
                        await self._render(row_id, keyboard="main")

    async def _send_linked(self, message: TelegramMessageRow, event: EventRow) -> None:
        """The same person on the other cameras (a face or the clothes said so): each
        linked event's best frame, with its camera and time, then its clip, as replies to
        the alert (ADR-0022)."""
        incident = (event.intent or {}).get("incident")
        if not isinstance(incident, Mapping) or incident.get("role") != "alert":
            return
        assert message.message_id is not None
        links = [
            link for link in incident.get("links") or []
            if isinstance(link, Mapping) and link.get("evidence") in ("face", "look")
        ][:LINKED_MEDIA]  # fmt: skip
        if not links:
            return
        current = await self.db.get_telegram_message(message.id)
        if current is None or current.data.get("linked_sent"):
            return  # the links came late and the other path sent them already
        await self._merge_data(message.id, linked_sent=True)
        for link in links:
            linked = await self.db.get_event(str(link.get("event_id")))
            if linked is None:
                continue
            frames, clip = self._media_for(linked)
            lines = say.incident_lines(
                {"role": "alert", "links": [link]}, camera_name=self.camera_name,
                titles=lambda _label: "", now=self._clock(),
            )  # fmt: skip
            caption = escape(lines[0]) if lines else None
            if frames:
                upload = (frames[0].name, await asyncio.to_thread(frames[0].read_bytes),
                          "image/jpeg")  # fmt: skip
                await self.api.send_reply_file(
                    message.chat_id, "photo", upload, reply_to=message.message_id,
                    thread_id=message.thread_id, caption=caption,
                )  # fmt: skip
                caption = None
            cut = await self._excerpt(linked, clip) if clip is not None else None
            sending = cut.path if cut is not None else clip
            if sending is not None and sending.stat().st_size / 1_000_000 <= self.tg.max_video_mb:
                upload = (sending.name, await asyncio.to_thread(sending.read_bytes), "video/mp4")
                await self.api.send_reply_file(
                    message.chat_id, "video", upload, reply_to=message.message_id,
                    thread_id=message.thread_id, caption=caption,
                )  # fmt: skip

    def _log_timing(
        self,
        message: TelegramMessageRow,
        event: EventRow,
        timing: Mapping[str, Any],
        failed: str | None,
    ) -> None:
        """One line per alert and recipient: where the time went (recipients by number:
        a chat id never goes to the log)."""
        chats = self.tg.recipient_chats
        number = chats.index(message.chat_id) + 1 if message.chat_id in chats else 0

        def since(key: str, base: str) -> str:
            a, b = timing.get(key), timing.get(base)
            if not isinstance(a, int | float) or not isinstance(b, int | float):
                return "-"
            return f"{a - b:.1f} s"

        timing = {**timing, "event": event.started_at}
        logger.info(
            "alert %s %s → recipient %d/%d: verdict %s after the clip started, text %s after "
            "the verdict (sending took %s), best frame %s after the text, frames and clip "
            "%s after the text%s",
            event.id, event.camera, number, len(chats), since("verdict", "event"),
            since("text", "verdict"), since("text", "text_started"), since("frame", "text"),
            since("media", "text"), f"; media failed: {failed}" if failed else "",
        )  # fmt: skip

    async def _collapse(
        self, chat: int, last: TelegramMessageRow, row: EventRow, verdict: Mapping[str, Any]
    ) -> TelegramMessageRow | None:
        try:
            await self.db.insert_telegram_message(
                chat, "collapsed", thread_id=last.thread_id, message_id=last.message_id,
                event_id=row.id, camera=row.camera, level=verdict.get("level"),
                data={"into": last.id},
            )  # fmt: skip
        except ValueError:
            return None
        data = dict(last.data)
        line = say.extra_line(row.started_at, said(verdict), now=self._clock())
        data["extra"] = [*(data.get("extra") or []), line]
        # a later act that wakes anyone (ADR-0038): its own frame and clip under the alert,
        # not only a line; the first clip of the visit may not show what it was about
        policy = self._policy(row.policy or verdict.get("policy"))
        media = policy is not None and policy.wake_for(verdict.get("label")) is Wake.always
        media = media and int(data.get("collapsed_media", 0)) < COLLAPSED_MEDIA
        if media:
            data["collapsed_media"] = int(data.get("collapsed_media", 0)) + 1
        await self.db.update_telegram_message(last.id, data=data)
        self.status.collapsed += 1
        await self._edit(last.id)
        if media and last.message_id is not None:
            self._spawn(self._send_collapsed(last, row, line), "collapsed media")
        return await self.db.get_telegram_message(last.id)

    async def _send_collapsed(
        self, message: TelegramMessageRow, event: EventRow, line: str
    ) -> None:
        """A collapsed alert's best frame, with its line, then its clip, as replies to the
        alert it joined (ADR-0038)."""
        assert message.message_id is not None
        frames, clip = self._media_for(event)
        caption: str | None = escape(line)
        if frames:
            upload = (frames[0].name, await asyncio.to_thread(frames[0].read_bytes), "image/jpeg")
            await self.api.send_reply_file(
                message.chat_id, "photo", upload, reply_to=message.message_id,
                thread_id=message.thread_id, caption=caption,
            )  # fmt: skip
            caption = None
        cut = await self._excerpt(event, clip) if clip is not None else None
        sending = cut.path if cut is not None else clip
        if sending is not None and sending.stat().st_size / 1_000_000 <= self.tg.max_video_mb:
            upload = (sending.name, await asyncio.to_thread(sending.read_bytes), "video/mp4")
            await self.api.send_reply_file(
                message.chat_id, "video", upload, reply_to=message.message_id,
                thread_id=message.thread_id, caption=caption,
            )  # fmt: skip

    async def _edit(self, row_id: int) -> None:
        """Render an alert again; when Telegram cannot be reached, it waits in the queue."""
        try:
            await self._render(row_id, keyboard="main")
        except TelegramError as exc:
            if not (exc.transient and self._may_wait()):
                raise
            await self._keep(row_id, "edit", exc)

    def _media_for(self, row: EventRow) -> tuple[list[Path], Path | None]:
        """The album's frames and the clip. Frames that show the subject (`intent.album`:
        the best moments of faces, the frames the judge said show what it is about);
        without those, the judged frames from the first one with a person in it; else
        the key frames from the clip's dataset sidecar, else the snapshot. At most
        `frames`: an album of an empty street tells nobody anything."""
        clip = Path(row.clip_path) if row.clip_path else None
        album = subject_frames(row)
        if album:
            return album[: self.tg.frames], clip if clip and clip.is_file() else None
        frames = judged_frames(row)
        verdict = alerting_verdict(row.intent, row.policy)
        seen_at = verdict.get("person_at_s")
        timed = [
            (Path(f["path"]), f.get("t"))
            for f in (row.intent or {}).get("frames") or []
            if isinstance(f, Mapping) and isinstance(f.get("path"), str)
        ]
        if isinstance(seen_at, int | float) and frames:
            later = [
                path for path, at in timed
                if isinstance(at, int | float) and at >= seen_at - 0.05 and path.is_file()
            ]  # fmt: skip
            if later:
                return later[: min(2, self.tg.frames)], clip if clip and clip.is_file() else None
        if frames:
            return spread(frames, min(2, self.tg.frames)), clip if clip and clip.is_file() else None
        if clip is not None and clip.is_file():
            root = clip.parent.parent if clip.parent.name == "clips" else clip.parent
            with contextlib.suppress(OSError, ValueError, ValidationError):
                incident = clip_incident(ClipFolderConfig(path=root, camera=row.camera), clip)
                frames = [Path(m) for m in incident.media[1:] if Path(m).is_file()]
        if not frames and row.snapshot_path and Path(row.snapshot_path).is_file():
            frames = [Path(row.snapshot_path)]
        return spread(frames, self.tg.frames), clip if clip and clip.is_file() else None

    def _keyboard(
        self,
        row_id: int,
        row: EventRow,
        *,
        keyboard: str = "main",
        data: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The buttons under an alert. Before any answer: 👍 useful 👎 not useful / Who is
        it? (ADR-0033). 👎 asks why with one tap (`reasons`). Once rated, the alert says
        what was chosen in a line and keeps one button, ↩️ correct, that brings the two
        back (`fix`) for a new answer replacing the old. Faces decided keep their own small
        button ("👤 familiar “Neighbour”"). An answer given before ADR-0033 keeps its old
        one-button form, which takes the answer back. No bulky keyboards stay on old
        alerts."""
        data = data or {}

        def button(text: str, code: str) -> dict[str, str]:
            return {"text": text, "callback_data": f"a:{row_id}:{code}"}

        report = self._report(row)
        faces = [] if report is None else report.seen[:3]
        if keyboard == "reasons":
            listed = [button(r.button, f"r:{r.code}") for r in reasons.OFFERED]
            rows = [listed[i : i + 2] for i in range(0, len(listed), 2)]
            rows.append([button(t("kb.no_reason"), "rn")])
            return {"inline_keyboard": rows}
        if keyboard == "picker" and len(faces) == 1:
            keyboard = f"face:{faces[0].n}"
        if keyboard == "picker":
            rows = [
                [button(t("kb.face", n=face.n, word=self._face_word(face)), f"f:{face.n}")]
                for face in faces
            ]
            rows.append([button(t("kb.back"), "back")])
            return {"inline_keyboard": rows}
        if keyboard.startswith("face:") and report is not None:
            n = int(keyboard.removeprefix("face:"))
            face = report.get(n)
            people = self._people_store.people() if self._people_store is not None else []
            rows = []
            if self.tg.names and people:
                ours = [
                    button(t("kb.ours", name=p.name), f"p:{n}:{i}")
                    for i, p in enumerate(people[:6])
                ]
                rows += [ours[i : i + 2] for i in range(0, len(ours), 2)]
            if self._identities is not None:
                if self.tg.names:
                    familiar = [r for r in self._identities.entries(status="familiar") if r.name][
                        :4
                    ]
                    known = [
                        button(t("kb.familiar", name=r.name), f"i:{n}:{r.id}") for r in familiar
                    ]
                    rows += [known[i : i + 2] for i in range(0, len(known), 2)]
                rows.append(
                    [
                        button(t("kb.new_familiar"), f"nf:{n}"),
                        button(t("kb.new_identity"), f"ni:{n}"),
                    ]
                )
            rows.append([button(t("kb.stranger"), f"s:{n}")])
            if face is not None and face.confirmed:
                rows.append([button(t("kb.undo_face"), f"u:{n}")])
            rows.append([button(t("kb.back"), "back")])
            return {"inline_keyboard": rows}
        answered = bool(data.get("answer")) or say.rated(data)
        decided = {
            str(k): str(v) for k, v in (data.get("faces") or {}).items() if isinstance(v, str)
        }
        extra = self._extra_buttons(row_id, row, data)
        if keyboard == "fix" or (not answered and not decided):
            second = [button(t("kb.who"), "own")] if self._can_say_ours(row) else []
            if keyboard == "fix":
                second.append(button(t("kb.back"), "back"))
            rows = [[button(t("kb.useful"), "ok"), button(t("kb.not_useful"), "no")]]
            rows += [second] if second else []
            return {"inline_keyboard": rows + ([extra] if extra else []) + self._alarm_rows()}
        line: list[dict[str, str]] = []
        if say.rated(data):
            line.append(button(t("kb.fix"), "fix"))
        elif answered:  # an answer from before ADR-0033: its one button takes it back
            line.append(button(say.answer_button(data), "undo"))
        else:
            line += [button("👍", "ok"), button("👎", "no")]
        for number, word in sorted(decided.items())[:2]:
            line.append(button(f"👤 {word}", f"u:{number}"))
        if not decided and answered and self._can_say_ours(row):
            line.append(button(t("kb.who"), "own"))
        return {"inline_keyboard": [line] + ([extra] if extra else []) + self._alarm_rows()}

    def _alarm_rows(self) -> list[list[dict[str, str]]]:
        """The alarm's button under an alert: switch it on (asked again first), or off."""
        if self.alarm is None:
            return []
        if self.alarm.on:
            return [[{"text": t("kb.alarm_off"), "callback_data": "al:off"}]]
        return [[{"text": t("kb.alarm_on"), "callback_data": "al:ask"}]]

    def _extra_buttons(
        self, row_id: int, row: EventRow, data: Mapping[str, Any] | None = None
    ) -> list[dict[str, str]]:
        """Buttons that look, not answer: the whole recording when the alert went with an
        excerpt of it, and the other cameras at that moment (ADR-0017) when there are
        other clip-folder cameras to look at."""
        if not row.clip_path:
            return []
        buttons: list[dict[str, str]] = []
        cut = (data or {}).get("excerpt")
        if isinstance(cut, Mapping) and isinstance(cut.get("of"), int | float):
            whole = t("kb.whole_clip", span=say.span(float(cut["of"])))
            buttons.append({"text": whole, "callback_data": f"a:{row_id}:v"})
        if len(self.config.clip_folders) >= 2:
            buttons.append({"text": t("kb.other_cameras"), "callback_data": f"a:{row_id}:x"})
        return buttons

    @staticmethod
    def _face_word(face: Any) -> str:
        if face.status == "known":
            return str(face.name or face.person)
        if face.identity is not None:
            return face.identity.name or f"№{face.identity.id}"
        return t("face.small") if face.status == "unclear" else t("face.unknown")

    def _report(self, row: EventRow) -> PeopleReport | None:
        try:
            return PeopleReport.model_validate((row.intent or {}).get("people"))
        except ValidationError:
            return None

    def _can_say_ours(self, row: EventRow) -> bool:
        """ "Who is it?" when a face was found and there is something to say about it: an
        enrolled person (with `names`), or anonymous identities."""
        report = self._report(row)
        if report is None or not report.seen or self._people_store is None:
            return False
        return self._identities is not None or (self.tg.names and bool(self._people_store.people()))

    async def _render(self, row_id: int, *, keyboard: str = "main") -> None:
        message = await self.db.get_telegram_message(row_id)
        if message is None or message.message_id is None or message.event_id is None:
            return
        event = await self.db.get_event(message.event_id)
        if event is None:
            return
        verdict = alerting_verdict(event.intent, event.policy)
        policy = self._policy(event.policy or verdict.get("policy"))
        facts = self._facts(event, verdict, policy, message.data)
        await self.api.edit_message_text(
            message.chat_id,
            message.message_id,
            say.alert_text(facts, now=self._clock()),
            reply_markup=self._keyboard(row_id, event, keyboard=keyboard, data=message.data),
        )

    # --- updates: commands and buttons -----------------------------------------------------

    async def _poll(self) -> None:
        with contextlib.suppress(TelegramError):
            await self.api.set_my_commands([(name, t(f"cmd.{name}")) for name in COMMANDS])
        raw = await self.db.get_meta(OFFSET_KEY)
        offset = int(raw) if raw and raw.isdigit() else None
        delay = 1.0
        while True:
            try:
                updates = await self.api.get_updates(offset)
                self.status.polling = True
                self._online.set()  # what waits for Telegram goes now (_pause)
                delay = 1.0
            except TelegramError as exc:
                self.status.polling = False
                if exc.code is None or exc.transient:
                    self._online.clear()
                await self._failed("poll", exc)
                if exc.code in (401, 404):
                    delay = 600.0  # a revoked token will not come back by itself
                elif exc.code == 409:
                    delay = 30.0  # another getUpdates consumer or a webhook
                else:
                    delay = min(delay * 2, 60.0)
                await self._sleep(delay)
                continue
            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                try:
                    await self.handle_update(update)
                except Exception as exc:
                    await self._failed("update", exc)
            if updates and offset is not None:
                await self.db.set_meta(OFFSET_KEY, str(offset))
            await asyncio.sleep(0)  # an empty answer must never become a busy loop

    def allowed(self, chat: object) -> bool:
        return isinstance(chat, int) and chat in self.tg.allowed_chats

    async def handle_update(self, update: Mapping[str, Any]) -> None:
        callback = update.get("callback_query")
        if isinstance(callback, Mapping):
            await self._button(callback)
            return
        message = update.get("message")
        if isinstance(message, Mapping):
            if self.allowed((message.get("chat") or {}).get("id")) and await self.review.reply(
                message
            ):
                return
            if await self._prompt_reply(message):
                return
            text = message.get("text")
            if isinstance(text, str) and not text.startswith("/"):
                await self._question(message)
                return
            await self._command(message)

    async def _command(self, message: Mapping[str, Any]) -> None:
        chat = (message.get("chat") or {}).get("id")
        text = message.get("text")
        if not self.allowed(chat) or not isinstance(text, str) or not text.startswith("/"):
            return
        assert isinstance(chat, int)
        if self._clock() - float(message.get("date") or 0) > COMMAND_MAX_AGE_S:
            return
        thread = message.get("message_thread_id")
        thread = thread if isinstance(thread, int) else None
        word, _sep, rest = text[1:].partition(" ")
        command = word.split("@", 1)[0].lower()
        now = self._clock()
        if command == "status":
            text = await self.status_text()
            markup = None
            if self.alarm is not None:
                text += "\n" + self._alarm_line()
                markup = {"inline_keyboard": self._alarm_rows()}
            await self.api.send_message(chat, text, thread_id=thread, reply_markup=markup)
            if self.cloud is not None and self.cloud.off is not None:
                at = self.cloud.off.get("at")
                when = hhmm(float(at), now) if isinstance(at, int | float) else "?"
                await self.api.send_message(
                    chat, t("cloud.is_off", time=when), thread_id=thread,
                    reply_markup=_cloud_keyboard("on"),
                )  # fmt: skip
            if chat in self.tg.recipient_chats:
                await self.send_digest(chat, thread=thread)
        elif command == "live":
            await self.api.send_message(chat, say.live_text(), thread_id=thread)
        elif command == "quiet":
            until = (
                None
                if rest.strip().lower() in QUIET_OFF_WORDS
                else now + (self.tg.seconds("quiet_for"))
            )
            await self.db.set_meta(QUIET_KEY.format(chat=chat), repr(until or 0.0))
            await self.api.send_message(chat, say.quiet_text(until, now=now), thread_id=thread)
        elif command in testmode.COMMAND_WORDS:
            await self.test_command(chat, thread, rest)
        elif command == "tuning":
            await self.send_tuning(chat, thread=thread)
        elif command in LABEL_WORDS:
            if self.review.may_review(chat):  # cutting the clip takes seconds: not here
                self._background(self.review.start(chat, thread), "review")
            else:
                await self.api.send_message(chat, t("review.not_here"), thread_id=thread)
        elif command in VACATION_WORDS:
            await self.vacation_command(chat, rest, thread=thread)
        elif command in CHAT_WORDS:
            await self.chat_command(chat, thread=thread)
        elif command in ("start", "help"):
            await self.api.send_message(chat, say.help_text(), thread_id=thread)

    async def _button(self, callback: Mapping[str, Any]) -> None:
        message = callback.get("message")
        callback_id = str(callback.get("id") or "")
        if not isinstance(message, Mapping):
            return
        chat = (message.get("chat") or {}).get("id")
        if not self.allowed(chat):
            return  # never answer strangers, not even with an error
        parts = str(callback.get("data") or "").split(":")
        if parts[0] in (REVIEW_PREFIX, REVIEW_GO):
            assert isinstance(chat, int)  # allowed() said so
            try:
                said = await self.review.button(chat, message, str(callback.get("data")))
            except TelegramError as exc:
                await self._failed("review", exc)
                said = t("review.failed")
            await self.api.answer_callback_query(callback_id, said)
            return
        if parts[0] == SUGGESTION_PREFIX and len(parts) == 3:
            assert isinstance(chat, int)  # allowed() said so
            said = await self.suggestions.button(chat, message, str(callback.get("data")))
            await self.api.answer_callback_query(callback_id, said)
            return
        if len(parts) == 2 and parts[0] == "b":
            await self.api.answer_callback_query(
                callback_id, await self.cloud_button(parts[1], message)
            )
            return
        if len(parts) == 2 and parts[0] == "tm":
            await self.api.answer_callback_query(
                callback_id, await self.test_button(parts[1], message)
            )
            return
        if len(parts) == 2 and parts[0] == "ch" and parts[1] in ("local", "cloud"):
            await self.api.answer_callback_query(
                callback_id, await self.chat_button(parts[1], message)
            )
            return
        if len(parts) == 2 and parts[0] == "al" and parts[1] in ("ask", "yes", "no", "off"):
            assert isinstance(chat, int)  # allowed() said so
            said = await self.alarm_button(parts[1], chat, message, callback.get("from"))
            await self.api.answer_callback_query(callback_id, said)
            return
        if len(parts) == 2 and parts[0] == "v" and parts[1] in ("on", "off"):
            await self.api.answer_callback_query(
                callback_id, await self.vacation_button(parts[1] == "on", message)
            )
            return
        if len(parts) == 3 and parts[0] == "c" and parts[1].isdigit() and parts[2] == "undo":
            assert isinstance(chat, int)  # allowed() said so
            said = await self.undo_calibration(int(parts[1]), chat, message)
            await self.api.answer_callback_query(callback_id, said)
            return
        if len(parts) < 3 or parts[0] != "a" or not parts[1].isdigit():
            await self.api.answer_callback_query(callback_id)
            return
        row = await self.db.get_telegram_message(int(parts[1]))
        if (
            row is None
            or row.chat_id != chat
            or row.message_id != message.get("message_id")
            or row.event_id is None
        ):
            await self.api.answer_callback_query(callback_id, t("toast.gone"))
            return
        code = parts[2]
        toast: str | None = None
        if code == "own":
            await self._render(row.id, keyboard="picker")
            toast = t("toast.who")
        elif code == "back":
            await self._render(row.id, keyboard="main")
        elif code == "ok":
            toast = await self.rate(row, useful=True)
        elif code == "unk":  # "not sure" under an alert sent before ADR-0033
            toast = await self.answer(row, "unsure")
        elif code == "no":
            await self.rate(row, useful=False, keyboard="reasons")
            toast = t("toast.why_not_useful")
        elif code == "r" and len(parts) == 4 and parts[3] in reasons.BY_CODE:
            if parts[3] == "other":
                await self._ask(row, "reason")
                toast = t("toast.reply_what")
            else:
                toast = await self.rate(row, useful=False, reason=parts[3])
        elif code == "rn":
            await self._render(row.id, keyboard="main")
            await safe_review(self.calibration)  # a 👎 without a reason counts too
        elif code == "fix":
            await self._render(row.id, keyboard="fix")
            toast = t("toast.fix")
        elif code == "undo":
            toast = await self.take_back(row)
        elif code == "p" and len(parts) == 5 and parts[3].isdigit() and parts[4].isdigit():
            toast = await self.confirm_ours(row, int(parts[3]), int(parts[4]))
        elif code == "f" and len(parts) == 4 and parts[3].isdigit():
            await self._render(row.id, keyboard=f"face:{parts[3]}")
            toast = t("toast.face_who", n=parts[3])
        elif code in ("i", "s", "u") and len(parts) >= 4 and parts[3].isdigit():
            face = int(parts[3])
            choice: str | IdentityChoice | None = STRANGER if code == "s" else None
            if code == "i" and len(parts) == 5 and parts[4].isdigit():
                choice = IdentityChoice(identity=int(parts[4]))
            toast = await self.face_decision(row, face, choice)
        elif code in ("nf", "ni") and len(parts) == 4 and parts[3].isdigit():
            await self._ask(row, "familiar" if code == "nf" else "unknown", face=int(parts[3]))
            toast = t("toast.reply_name")
        elif code == "x":
            await self.api.answer_callback_query(callback_id, t("toast.collecting"))
            self._background(self.send_other_cameras(row), "other cameras")
            return
        elif code == "v":
            await self.api.answer_callback_query(callback_id, t("toast.whole_clip"))
            self._background(self.send_whole_clip(row), "whole clip")
            return
        await self.api.answer_callback_query(callback_id, toast)

    def _background(self, work: Awaitable[Any], what: str) -> None:
        """Slow work (stitching, a question to the model) off the update loop, so buttons
        and commands keep being answered meanwhile; failures are reported, never raised."""

        async def run() -> None:
            try:
                await work
            except Exception as exc:
                await self._failed(what, exc)

        task = asyncio.create_task(run(), name=f"telegram:{what}")
        self._work.add(task)
        task.add_done_callback(self._work.discard)

    async def send_other_cameras(
        self,
        message: TelegramMessageRow,
        *,
        reply_to: int | None = None,
        at: float | None = None,
        event: EventRow | None = None,
    ) -> str:
        """The cameras at the moment of the alert's event (or `at`) as one mosaic video
        answering the alert, with what each camera recorded; said plainly when no other
        camera recorded anything. Returns what was said, for the conversation."""
        if event is None:
            assert message.event_id is not None
            event = await self.db.get_event(message.event_id)
        if event is None:
            return t("event.deleted")
        target = reply_to if reply_to is not None else message.message_id
        await self.api.send_chat_action(
            message.chat_id, "upload_video", thread_id=message.thread_id
        )
        linked = await find_linked(
            event, self.config, self.db, at=at,
            archive=self._archive_source(message.chat_id, message.thread_id, target),
        )  # fmt: skip
        cameras = [folder.camera for folder in self.config.clip_folders]
        lines = describe(linked, camera_name=self.camera_name, configured=cameras)
        try:
            made = await mosaic(linked, self.config)
        except (MediaToolError, OSError, ValueError) as exc:
            logger.warning("mosaic for %s failed: %s", event.id, exc)
            made = None
            lines.append(t("mosaic.failed"))  # the reason is in the log only
        if made is None:
            text = say.no_mosaic_text(linked.window.moment, lines)
            await self.api.send_message(
                message.chat_id, text, thread_id=message.thread_id, reply_to=target
            )
            return text
        names = [self.camera_name(camera) for camera in made.cameras]
        places = [made.place(i) for i in range(len(made.cameras))]
        approximate = {self.camera_name(c.camera) for c in linked.clips if c.approximate}
        caption = say.mosaic_caption(
            linked.window.start, linked.window.end, list(zip(names, places, strict=True)),
            lines, approximate,
        )  # fmt: skip
        for part, video in enumerate(made.files, start=1):
            text = caption if part == 1 else t("mosaic.part", n=part, total=len(made.files))
            upload = (video.name, await asyncio.to_thread(video.read_bytes), "video/mp4")
            assert target is not None
            await self.api.send_reply_file(
                message.chat_id, "video", upload, reply_to=target,
                thread_id=message.thread_id, caption=text, size=(made.width, made.height),
            )  # fmt: skip
        return caption

    # --- questions in plain words (ADR-0017) ------------------------------------------------

    async def _question(self, message: Mapping[str, Any]) -> None:
        """A free-text message from an allowed chat: a question for the assistant. A reply
        to an alert (or to its album, or to an answer about it) makes that event the
        context. Answered off the update loop: the local model can take minutes."""
        chat = (message.get("chat") or {}).get("id")
        text = str(message.get("text") or "").strip()
        if not self.allowed(chat) or not text or self._assistant is None:
            return
        assert isinstance(chat, int)
        if self._clock() - float(message.get("date") or 0) > COMMAND_MAX_AGE_S:
            return
        event_id = None
        replied = message.get("reply_to_message")
        if isinstance(replied, Mapping) and isinstance(replied.get("message_id"), int):
            found = await self.db.telegram_message_at(chat, int(replied["message_id"]))
            event_id = None if found is None else found.event_id
        thread = message.get("message_thread_id")
        asked = message.get("message_id")
        self._background(
            self._answer_question(
                chat, text, event_id,
                thread=thread if isinstance(thread, int) else None,
                asked=asked if isinstance(asked, int) else None,
            ),
            "question",
        )  # fmt: skip

    async def _answer_question(
        self, chat: int, text: str, event_id: str | None, *, thread: int | None, asked: int | None
    ) -> None:
        assert self._assistant is not None
        async with self._question_lock:  # one at a time: the model is shared anyway
            await self.api.send_chat_action(chat, "typing", thread_id=thread)
            self._asking_chat = chat
            self._asking = (chat, thread, asked)
            self._assistant.answering = None  # not the last question's model
            work = asyncio.ensure_future(self._assistant.answer(text, event_id=event_id))
            placeholder: int | None = None
            done, _pending = await asyncio.wait({work}, timeout=WAIT_SAY_S)
            if not done:
                # which model it waits for: the local one queues behind the judge
                who = self._assistant.answering or await self._assistant.backend()
                sent = await self.api.send_message(
                    chat, t("ask.wait_cloud" if who == "cloud" else "ask.wait"),
                    thread_id=thread, reply_to=asked, silent=True,
                )  # fmt: skip
                placeholder = sent.get("message_id") if isinstance(sent, dict) else None
            reply = await work
            # never the model's tool transcript (17.11: «[tool_result]{…}» reached the chat)
            body = reply.text if reply.fast else escape(clean_answer(reply.text))
            if not body.strip():
                body = escape(t("assistant.no_answer").strip())
            answer = await self.api.send_message(
                chat, say.truncate(body), thread_id=thread, reply_to=asked,
            )  # fmt: skip
            if isinstance(placeholder, int):
                with contextlib.suppress(TelegramError):
                    await self.api.delete_message(chat, placeholder)
            target = answer.get("message_id")
            if isinstance(target, int):
                await self.db.insert_telegram_message(
                    chat, "answer", thread_id=thread, message_id=target, event_id=event_id,
                    data={"question": text[:200], "model_calls": reply.model_calls,
                          "by": reply.by},
                )  # fmt: skip
            for media in reply.media:
                upload = (media.path.name, await asyncio.to_thread(media.path.read_bytes),
                          "video/mp4")  # fmt: skip
                assert isinstance(target, int)
                sent_video = await self.api.send_reply_file(
                    chat, "video", upload, reply_to=target, thread_id=thread,
                    caption=media.caption or None, size=media.size,
                )  # fmt: skip
                video_id = sent_video.get("message_id")
                if isinstance(video_id, int):
                    await self.db.insert_telegram_message(
                        chat, "answer", thread_id=thread, message_id=video_id,
                        event_id=event_id, data={"media": media.path.name},
                    )  # fmt: skip

    async def _mark_from_question(self, event_id: str, answer: str, reason: str | None) -> str:
        """`mark_event` from a question: the same as the alert's buttons in that chat."""
        chat = self._asking_chat
        rows = [m for m in await self.db.telegram_alerts_for_event(event_id) if m.chat_id == chat]
        alert = next((m for m in rows if m.kind == "alert"), None)
        if alert is None:
            return t("toast.no_alert_here")
        if answer == "wrong" and reason not in reasons.BY_CODE:
            reason = None
        if answer == "test":  # right, and staged by one of us: never a 👎 (ADR-0022)
            return await self.rate(alert, useful=True, test=True)
        if answer in ("right", "wrong"):  # a question's "right" is useful, "wrong" is not
            return await self.rate(alert, useful=answer == "right", reason=reason)
        return await self.answer(alert, "unsure")

    async def _digest_for_question(self) -> str:
        chat = self._asking_chat or self.tg.recipient_chats[0]
        text = say.day_digest_text(await self.day(chat), now=self._clock(), evening=False)
        return re.sub(r"<[^>]+>", "", text)

    # --- answers about the verdict --------------------------------------------------------

    async def answer(
        self,
        message: TelegramMessageRow,
        answer: say.Answer,
        *,
        reason: str | None = None,
        note: str | None = None,
        keyboard: str = "main",
        test: bool = False,
        useful: bool | None = None,
    ) -> str:
        """Record one answer about the verdict: the event's feedback and review, a
        reviewed label (with the reason, when given), and the alert's buttons shrink to
        one that says what was chosen. A new answer replaces the previous one, which is
        taken back first. Returns the short toast shown on the phone. `useful`: the
        answer is a rating (ADR-0033, `rate`); `answer` is then what it says about the
        verdict, and `feedback` the usefulness."""
        assert message.event_id is not None
        event = await self.db.get_event(message.event_id)
        if event is None:
            return t("event.deleted_short")
        data = dict(message.data)
        same = data.get("answer") == answer and data.get("label_prev") is not None
        if data.get("answer") and not same:
            await self._unlabel(event, data)
        verdict = alerting_verdict(event.intent, event.policy)
        policy = self._policy(event.policy or verdict.get("policy"))
        if useful is not None:
            feedback: str | None = "up" if useful else "down"
        else:
            feedback = "up" if answer == "right" else "down" if answer == "wrong" else None
        await self.db.set_event_feedback(event.id, feedback)
        review: dict[str, Any] = {"answer": answer, "at": self._clock()}
        if useful is not None:
            review["useful"] = useful
        if reason:
            review["reason"] = reason
        staged = testmode.is_test(event.intent)  # an event of test mode: never a label
        if test or staged:
            review["test"] = True  # staged by one of us: right, and kept apart in the numbers
        if note:
            review["note"] = note
        intent = dict(event.intent or {})
        intent["review"] = review
        await self.db.update_event(event.id, intent=intent)
        data.pop("problem", None)
        data.pop("label_pending", None)
        if self.tg.labels and event.clip_path and not staged:
            found = reasons.BY_CODE.get(reason or "")
            recorded = await self._label(
                event, verdict, policy, answer, reason=reason,
                truth=found.truth if found else (), note=note,
            )  # fmt: skip
            if recorded == "pending":  # an early alert: labelled when its clip is attached
                data["label_pending"] = True
            elif recorded == "failed":
                data["problem"] = True
            elif not same:
                data["label_prev"] = recorded.previous
        data.update(answer=answer, reason=reason, reason_note=note)
        if useful is not None:
            data["useful"] = useful
        else:
            data.pop("useful", None)
        data.pop("mark", None)  # an answer from before the one-button keyboard
        await self.db.update_telegram_message(message.id, data=data)
        await self._render(message.id, keyboard=keyboard)
        self.status.answers += 1
        if (useful is not None or answer in ("right", "wrong")) and keyboard == "main":
            await safe_review(self.calibration)  # 👍/👎 may change who is woken
        self._rated()
        return t("toast.marked", what=say.answer_button(data))

    async def rate(
        self,
        message: TelegramMessageRow,
        *,
        useful: bool,
        reason: str | None = None,
        note: str | None = None,
        keyboard: str = "main",
        test: bool = False,
    ) -> str:
        """👍 useful / 👎 not useful, with the reason when given (ADR-0033): the rating
        and what it says about the verdict (`vidette.preferences.ratings.correctness`:
        right, wrong, or not known until a reason is chosen)."""
        answer: say.Answer = correctness(useful, reason) or "unsure"
        return await self.answer(
            message, answer, reason=reason, note=note, keyboard=keyboard, test=test,
            useful=useful,
        )  # fmt: skip

    def _rated(self) -> None:
        """A rating changed: the judges' examples are read again, and a clear pattern
        may become a proposal (in the background, never in the way of the answer)."""
        if self.preferences is not None:
            self.preferences.forget()
        settings = self.config.understanding.preferences
        if settings.enabled and settings.suggest:
            self._background(self.suggestions.check(), "suggestions")

    async def take_back(self, message: TelegramMessageRow) -> str:
        """Undo the answer about the verdict: the event's feedback and review are
        cleared, the clip's label is put back the way it was, the full buttons return."""
        assert message.event_id is not None
        event = await self.db.get_event(message.event_id)
        data = dict(message.data)
        if event is not None:
            await self._unlabel(event, data)
            await self.db.set_event_feedback(event.id, None)
            intent = dict(event.intent or {})
            if intent.pop("review", None) is not None:
                await self.db.update_event(event.id, intent=intent)
        for key in (
            "answer",
            "reason",
            "reason_note",
            "label_prev",
            "problem",
            "label_pending",
            "mark",
            "useful",
        ):
            data.pop(key, None)
        await self.db.update_telegram_message(message.id, data=data)
        await self._render(message.id, keyboard="main")
        self._rated()
        return t("toast.answer_undone")

    async def _unlabel(self, event: EventRow, data: dict[str, Any]) -> None:
        previous = data.pop("label_prev", None)
        if not isinstance(previous, dict) or not event.clip_path:
            return
        try:
            await asyncio.to_thread(restore, Path(event.clip_path), previous)
        except FeedbackError as exc:
            logger.info("label of %s not restored: %s", event.id, exc)

    async def _label(
        self,
        event: EventRow,
        verdict: Mapping[str, Any],
        policy: PolicyConfig | None,
        answer: say.Answer,
        *,
        reason: str | None = None,
        truth: tuple[str, ...] = (),
        note: str | None = None,
    ) -> Recorded | Literal["pending", "failed"]:
        """The answer as a reviewed label in the clip's dataset; "pending" while an early
        alert's whole clip is still being recorded, "failed" when it cannot be a label
        (the reason goes to the log only: a person hears that the rating was kept)."""
        assert event.clip_path is not None
        scenarios = (
            {sid: s.description for sid, s in policy.scenario_configs().items()}
            if policy is not None
            else {}
        )
        judge = (event.intent or {}).get("judge") or "judge"
        live = LiveVerdict(
            by=f"{judge} {verdict.get('model') or ''} (live)".replace("  ", " "),
            scenario=verdict.get("label"),
            alert=event.state == EventState.confirmed.value,
            description=verdict.get("rationale"),
            confidence=verdict.get("confidence"),
            at=datetime.fromtimestamp(event.started_at).astimezone().replace(microsecond=0),
        )
        try:
            return await asyncio.to_thread(
                record, Path(event.clip_path), live, answer, scenarios=scenarios,
                reason=reason, truth=truth, note=note,
            )  # fmt: skip
        except ClipNotReadyError as exc:
            logger.info("label of %s waits for the whole clip: %s", event.id, exc)
            return "pending"
        except FeedbackError as exc:
            logger.warning("label of %s not written: %s", event.id, exc)
            return "failed"

    async def _label_pending(self, message: TelegramMessageRow, row: EventRow) -> None:
        """An answer given while only the early window existed becomes a label now that
        the whole clip is there (`refresh_event`)."""
        data = dict((await self.db.get_telegram_message(message.id) or message).data)
        answer = data.get("answer")
        if not data.get("label_pending") or answer not in ("right", "wrong", "unsure", "ours"):
            return
        if not self.tg.labels or not row.clip_path:
            return
        verdict = alerting_verdict(row.intent, row.policy)
        policy = self._policy(row.policy or verdict.get("policy"))
        reason = data.get("reason") if isinstance(data.get("reason"), str) else None
        note = data.get("reason_note") if isinstance(data.get("reason_note"), str) else None
        found = reasons.BY_CODE.get(reason or "")
        recorded = await self._label(
            row, verdict, policy, answer, reason=reason,
            truth=found.truth if found else (), note=note,
        )  # fmt: skip
        if recorded == "pending":
            return
        data.pop("label_pending", None)
        if recorded == "failed":
            data["problem"] = True
        else:
            data["label_prev"] = recorded.previous
        await self.db.update_telegram_message(message.id, data=data)

    # --- decisions about one face (ADR-0016) -----------------------------------------------

    def _face_context(self, event: EventRow) -> FaceContext:
        if self._people_store is None:
            raise StoreError("known people are off here")
        sighting = SightingContext(
            at=event.started_at,
            camera=event.camera,
            source=event.source or "event",
            source_id=event.source_ref or event.id,
            clip=event.clip_path,
        )
        return FaceContext(
            self._people_store,
            self._face_engine,
            self.config.storage.media_dir,
            f"event:{event.id}",
            self._identities,
            sighting,
        )

    async def face_decision(
        self, message: TelegramMessageRow, face: int, choice: str | IdentityChoice | None
    ) -> str:
        """A stranger, an identity (existing or new), or `None` to take the decision back;
        the face's button on the alert says what was decided. Returns the toast."""
        assert message.event_id is not None
        event = await self.db.get_event(message.event_id)
        report = None if event is None else self._report(event)
        if event is None or report is None:
            return t("toast.face_gone")
        try:
            ctx = self._face_context(event)
            if choice is None:
                done = await asyncio.to_thread(decisions.undo, report, face, ctx)
            else:
                done = await asyncio.to_thread(decisions.decide, report, face, choice, ctx)
        except (StoreError, IdentityError) as exc:
            return t("toast.failed", error=exc)[:190]
        intent = dict(event.intent or {})
        intent["people"] = report.model_dump(mode="json")
        await self.db.update_event(event.id, intent=intent)
        seen = report.get(face)
        mark = say.face_mark_line(
            None if seen is None else seen.model_dump(mode="json"), names=self.tg.names
        )
        data = dict(message.data)
        faces = {str(k): v for k, v in (data.get("faces") or {}).items()}
        labels = {str(k): v for k, v in (data.get("face_labels") or {}).items()}
        if done.answer:
            faces[str(face)] = mark.removeprefix(say.mark_prefix())
        else:
            faces.pop(str(face), None)
            previous = labels.pop(str(face), None)
            if isinstance(previous, dict) and event.clip_path:
                await self._unlabel(event, {"label_prev": previous})
        data["faces"], data["face_labels"] = faces, labels
        data.pop("mark", None)
        await self.db.update_telegram_message(message.id, data=data)
        await self._render(message.id, keyboard="main")
        self.status.answers += 1
        return mark.removeprefix("✅ ")[:190] if done.answer else t("toast.decision_undone")

    async def confirm_ours(self, message: TelegramMessageRow, face: int, person_index: int) -> str:
        """ "One of us: <name>": the face becomes that enrolled person's reference and, unless
        the level wakes for anyone, the clip is labelled as a household member."""
        assert message.event_id is not None
        event = await self.db.get_event(message.event_id)
        report = None if event is None else self._report(event)
        store = self._people_store
        people = store.people() if store is not None else []
        if event is None or report is None or not 0 <= person_index < len(people):
            return t("toast.person_gone")
        person = people[person_index]
        try:
            await asyncio.to_thread(
                decisions.decide, report, face, person.id, self._face_context(event)
            )
        except (StoreError, IdentityError) as exc:
            return t("toast.failed", error=exc)[:190]
        intent = dict(event.intent or {})
        intent["people"] = report.model_dump(mode="json")
        await self.db.update_event(event.id, intent=intent)
        verdict = alerting_verdict(event.intent, event.policy)
        policy = self._policy(event.policy or verdict.get("policy"))
        data = dict(message.data)
        faces = {str(k): v for k, v in (data.get("faces") or {}).items()}
        labels = {str(k): v for k, v in (data.get("face_labels") or {}).items()}
        faces[str(face)] = (
            t("face.ours_named", name=person.name) if self.tg.names else t("face.ours")
        )
        wakes_anyone = policy is not None and policy.wake_for(verdict.get("label")) is Wake.always
        if self.tg.labels and event.clip_path and not wakes_anyone and str(face) not in labels:
            recorded = await self._label(event, verdict, policy, "ours")
            if recorded == "failed":
                data["problem"] = True
            elif recorded != "pending":
                labels[str(face)] = recorded.previous
        data["faces"], data["face_labels"] = faces, labels
        data.pop("mark", None)
        await self.db.update_telegram_message(message.id, data=data)
        await self._render(message.id, keyboard="main")
        self.status.answers += 1
        return t("toast.marked", what=faces[str(face)])

    async def _ask(self, message: TelegramMessageRow, what: str, *, face: int = 0) -> None:
        """A forced reply: a name for a face (`familiar`, `unknown`) or, after 👎 and
        "Other", what it was (`reason`). Read only as a reply to this question, in an
        allowed chat; in memory, so after a restart the button is tapped again."""
        if what == "reason":
            text = t("prompt.what")
            hint = t("prompt.what_hint")
        else:
            who = t("prompt.who_familiar") if what == "familiar" else t("prompt.who_identity")
            text = t("prompt.name", who=who, face=face)
            hint = t("prompt.hint_familiar") if what == "familiar" else t("prompt.hint_name")
        sent = await self.api.send_message(
            message.chat_id,
            text,
            thread_id=message.thread_id,
            reply_markup={"force_reply": True, "selective": True, "input_field_placeholder": hint},
        )
        prompt_id = sent.get("message_id")
        if isinstance(prompt_id, int):
            self._prompts[(message.chat_id, prompt_id)] = (message.id, face, what)

    async def _prompt_reply(self, message: Mapping[str, Any]) -> bool:
        """A reply to one of the bot's questions: a name for a face, or what a false
        alarm was."""
        chat = (message.get("chat") or {}).get("id")
        replied = message.get("reply_to_message")
        text = message.get("text")
        if not self.allowed(chat) or not isinstance(replied, Mapping) or not isinstance(text, str):
            return False
        assert isinstance(chat, int)
        key = (chat, replied.get("message_id"))
        if not isinstance(key[1], int) or key not in self._prompts:
            return False
        row_id, face, what = self._prompts.pop((chat, key[1]))
        row = await self.db.get_telegram_message(row_id)
        if row is None or row.event_id is None:
            return True
        thread = message.get("message_thread_id")
        if what == "reason":
            note = " ".join(text.split())[:200]
            toast = await self.rate(row, useful=False, reason="other", note=note or None)
        else:
            name = " ".join(text.split())[:40]
            choice = IdentityChoice(name=None if name in ("", "-") else name, status=what)
            toast = await self.face_decision(row, face, choice)
        await self.api.send_message(
            chat,
            t("done", what=escape(toast)),
            thread_id=thread if isinstance(thread, int) else None,
        )
        return True

    # --- what waits for Telegram to answer again ------------------------------------------

    async def _resend(self) -> None:
        """The queue's worker: idle until something is queued (or finds what a restart
        left), then tries after a growing pause, at once when the poller hears Telegram
        again, until nothing waits."""
        first, longest = RESEND_RETRY_S
        delay = first
        while True:
            self._queued.clear()  # before looking: a send queued meanwhile wakes us again
            try:
                waiting = bool(self._dropped or await self.db.pending_telegram_messages())
            except Exception as exc:
                await self._failed("resend", exc)
                waiting = False
            if not waiting:
                delay = first
                await self._queued.wait()
                continue
            await self._pause(delay)
            try:
                done = await self.resend_pending()
            except Exception as exc:
                await self._failed("resend", exc)
                done = False
            delay = first if done else min(delay * 2, longest)

    async def resend_pending(self) -> bool:
        """Everything that waits for Telegram, oldest first: alerts go out marked as late
        (the time they were due in the text), under the usual rules (one camera's alerts
        within `collapse` of each other, by the time they were due, become one message);
        edits of alerts are redone. An alert older than `late_alerts_for`, or whose event
        is no longer an alert, is not sent: the chat gets one line saying how many were
        not, the digest lists them. Stops at the first failure that says Telegram is still
        out of reach. True when nothing waits any more."""
        window = self.tg.seconds("late_alerts_for")
        async with self._send_lock:
            for message in await self.db.pending_telegram_messages():
                waiting = message.data.get("pending")
                what = str(waiting.get("what")) if isinstance(waiting, Mapping) else "send"
                at = waiting.get("at") if isinstance(waiting, Mapping) else None
                # claimed before it goes: a crash during the send never sends it twice
                data = {k: v for k, v in message.data.items() if k != "pending"}
                await self.db.update_telegram_message(message.id, data=data)
                event = (
                    None if message.event_id is None else await self.db.get_event(message.event_id)
                )
                now = self._clock()
                kept = self._kept
                if what == "send":
                    alert = event is not None and event.state == EventState.confirmed.value
                    if event is None or not alert or now - message.created_at > window:
                        await self.db.delete_telegram_message(message.id)
                        if alert:
                            logger.warning(
                                "telegram: the alert for %s waited longer than "
                                "late_alerts_for; not sent",
                                message.event_id,
                            )
                            self._dropped.setdefault(message.chat_id, []).append(message.created_at)
                        continue
                    try:
                        await self._send_late(message, event, data)
                    except Exception as exc:  # a collapse whose edit failed for good
                        await self._failed("late alert", exc)
                else:
                    since = float(at) if isinstance(at, int | float) else message.created_at
                    fresh = await self.db.get_telegram_message(message.id)
                    if event is None or fresh is None or now - since > window:
                        continue  # the message stays as it was
                    if what == "refresh":
                        await self._refresh_or_keep(fresh, event)
                    else:
                        try:
                            await self._edit(fresh.id)
                        except Exception as exc:
                            await self._failed("edit", exc)
                if self._kept != kept:
                    break  # still out of reach: the rest waits for the next try
            for chat, times in list(self._dropped.items()):
                if await self._say_dropped(chat, times):
                    del self._dropped[chat]
        return not self._dropped and not await self.db.pending_telegram_messages()

    async def _send_late(
        self, message: TelegramMessageRow, event: EventRow, data: dict[str, Any]
    ) -> None:
        verdict = alerting_verdict(event.intent, event.policy)
        policy = self._policy(event.policy or verdict.get("policy"))
        rank = level_rank(policy, verdict.get("level"))
        last = await self.db.last_telegram_alert(
            message.chat_id, event.camera, since=message.created_at - self.tg.seconds("collapse"),
            until=message.created_at, tests=False,
        )  # fmt: skip
        if last is not None and last.event_id != event.id and last.data.get("rank", 99) <= rank:
            await self.db.delete_telegram_message(message.id)
            await self._collapse(message.chat_id, last, event, verdict)
            return
        data["rank"] = rank
        data["late"] = message.created_at
        await self._deliver(
            message.id, message.chat_id, message.thread_id, event, verdict, policy, data
        )

    async def _say_dropped(self, chat: int, times: list[float]) -> bool:
        """One line about alerts that waited too long; False while Telegram cannot take it
        (it is tried again with the queue, until a restart)."""
        try:
            await self.api.send_message(
                chat,
                say.dropped_text(times, now=self._clock()),
                thread_id=self._thread(chat, "alerts"),
            )
        except TelegramError as exc:
            await self._failed("late alerts note", exc)
            return not exc.transient
        return True

    # --- the archive failing (ADR-0039) ------------------------------------------------------

    async def archive_failing(self, error: str) -> None:
        """The archive cannot copy (its target is unreachable, most often): one line to the
        owner (the first allowed chat), in the alerts topic, without a sound. The worker
        calls it once a day; raises when Telegram did not take it, so it is tried again."""
        for chat in self.tg.allowed_chats[:1]:
            await self.api.send_message(
                chat, t("storage.failing", what=escape(error)[:200]),
                thread_id=self._thread(chat, "alerts"), silent=True, once=True,
            )  # fmt: skip

    # --- the paid model's daily cap (ADR-0028) ---------------------------------------------

    async def ask_over_cap(self, question: OverCap) -> None:
        """The paid model crossed its daily cap: ask the owner (the first allowed chat), in
        the alerts topic, whether to keep it on. Raises when Telegram did not take it, so
        the switch asks again later."""
        for chat in self.tg.allowed_chats[:1]:
            await self.api.send_message(
                chat, say.over_cap_text(question), thread_id=self._thread(chat, "alerts"),
                reply_markup=_cloud_keyboard("go", "off"), once=True,
            )  # fmt: skip

    async def cloud_button(self, action: str, message: Mapping[str, Any]) -> str | None:
        """The buttons keep going (`go`), switch off (`off`) and switch back on (`on`):
        the switch, then the pressed message says what is in force now, in one line."""
        switch = self.cloud
        if switch is None:
            return t("toast.gone")
        chat = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")
        if action == "go":
            question = await switch.answer("continue")
            text = t("cloud.went_on")
            if question is not None:
                text = f"{say.over_cap_text(question)}\n{text}"
            markup: dict[str, Any] | None = None
            toast = t("toast.cloud_go")
        elif action == "off":
            if switch.off is None:
                await switch.switch_off("telegram")
            text, markup, toast = t("cloud.off_done"), _cloud_keyboard("on"), t("toast.cloud_off")
        elif action == "on":
            if switch.off is not None:
                await switch.switch_on("telegram")
            text, markup, toast = t("cloud.on_done"), _cloud_keyboard("off"), t("toast.cloud_on")
        else:
            return t("toast.gone")
        if isinstance(chat, int) and isinstance(message_id, int):
            try:
                await self.api.edit_message_text(chat, message_id, text, reply_markup=markup)
            except TelegramError as exc:  # the switch is set; only the words did not change
                await self._failed("paid model button", exc)
        return toast

    # --- test mode (vidette.testmode) -------------------------------------------------------

    def _test_on(self, window: testmode.Window) -> tuple[str, dict[str, Any]]:
        """The line that says a test is on, and its buttons: the other length, and stop."""
        now = self._clock()
        other = "15" if window.until - now > 16 * 60 else "60"
        text = t("testmode.on", time=say.clock(window.until, now=now))
        return text, _test_keyboard(other, "stop")

    async def _start_test(self, minutes: int, chat: int, thread: int | None) -> testmode.Window:
        window = await self.test_mode.start(minutes, chat=chat, thread=thread)
        self._test_changed.set()
        logger.info("test mode on until %s (%d min): the household counts as strangers",
                    say.clock(window.until), minutes)  # fmt: skip
        return window

    async def _stop_test(self) -> tuple[str, dict[str, Any] | None]:
        stopped = await self.test_mode.stop()
        self._test_changed.set()
        if stopped is None:
            return t("testmode.not_on"), _test_keyboard("15", "60")
        logger.info("test mode stopped early")
        return t("testmode.stopped"), None

    async def test_command(self, chat: int, thread: int | None, words: str) -> None:
        """`/test` (or its word in the bot's language, `testmode.COMMAND_WORDS`): on for 15
        minutes; `/test 60` for an hour; `/test stop`."""
        choice = testmode.minutes_from(words)
        markup: dict[str, Any] | None
        if choice == "stop":
            text, markup = await self._stop_test()
        elif choice is None or isinstance(choice, int):
            window = await self._start_test(choice or testmode.MINUTES[0], chat, thread)
            text, markup = self._test_on(window)
        else:
            text, markup = t("testmode.usage"), _test_keyboard("15", "60")
        await self.api.send_message(chat, text, thread_id=thread, reply_markup=markup)

    async def test_button(self, action: str, message: Mapping[str, Any]) -> str | None:
        """The buttons under test mode's messages: on for 15 or 60 minutes from now, or
        stop. The pressed message says what is in force now."""
        chat = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")
        thread = message.get("message_thread_id")
        if not isinstance(chat, int):
            return t("toast.gone")
        markup: dict[str, Any] | None
        if action in ("15", "60"):
            window = await self._start_test(
                int(action), chat, thread if isinstance(thread, int) else None
            )
            text, markup = self._test_on(window)
            toast = t("toast.test_on", time=say.clock(window.until, now=self._clock()))
        elif action == "stop":
            text, markup = await self._stop_test()
            toast = t("toast.test_off")
        else:
            return t("toast.gone")
        if isinstance(message_id, int):
            try:
                await self.api.edit_message_text(chat, message_id, text, reply_markup=markup)
            except TelegramError as exc:  # the switch is set; only the words did not change
                await self._failed("test mode button", exc)
        return toast

    async def end_test_mode(self) -> float | None:
        """Once a test is over, say so in one line, once, in the chat it was started from
        (with a button to start another); a test that ended while the service was down,
        up to TEST_END_SAY_S late, after that it is only marked as said. Returns how long
        until there may be something to say (None: not before a test starts or stops)."""
        window = self.test_mode.window
        now = self._clock()
        if window is None or window.said_end:
            return None
        if now < window.until:
            return window.until - now
        recent = now - window.until <= TEST_END_SAY_S
        if window.chat is not None and self.allowed(window.chat) and recent:
            try:
                await self.api.send_message(
                    window.chat, t("testmode.ended"), thread_id=window.thread,
                    reply_markup=_test_keyboard("15"),
                )  # fmt: skip
            except TelegramError as exc:
                await self._failed("test mode end", exc)
                if exc.transient:
                    return RESEND_RETRY_S[0]  # said when Telegram takes it
        await self.test_mode.end_said()
        logger.info("test mode ended by itself")
        return None

    async def _test_mode_loop(self) -> None:
        while True:
            self._test_changed.clear()
            try:
                wait = await self.end_test_mode()
            except Exception as exc:  # the loop survives anything
                await self._failed("test mode", exc)
                wait = 60.0
            changed = asyncio.ensure_future(self._test_changed.wait())
            waiting: set[asyncio.Future[Any]] = {changed}
            if wait is not None:
                waiting.add(asyncio.ensure_future(self._sleep(max(1.0, wait))))
            try:
                await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in waiting:
                    task.cancel()

    # --- calibration (ADR-0020) -------------------------------------------------------------

    def _calibration_what(self, policy: str, scenario: str, camera: str) -> str:
        return t(
            "cal.what",
            scenario=self._scenario_title(self._policy(policy), scenario),
            camera=self.camera_name(camera),
        )

    async def announce_calibration(self, changes: list[Change]) -> None:
        """One short line per change to every recipient, silently, in the alerts topic,
        with a button that takes it back."""
        for change in changes:
            row = change.row
            what = self._calibration_what(row.policy, row.scenario, row.camera)
            text = say.calibration_text(change.kind, what, row, change.evidence)
            markup = None
            if change.kind == "step":
                markup = {"inline_keyboard": [[
                    {"text": t("kb.cal_undo"), "callback_data": f"c:{row.id}:undo"}
                ]]}  # fmt: skip
            for chat in self.tg.recipient_chats:
                try:
                    await self.api.send_message(
                        chat, text, thread_id=self._thread(chat, "alerts"),
                        reply_markup=markup, silent=True, once=True,
                    )  # fmt: skip
                except TelegramError as exc:
                    await self._failed("calibration", exc)

    async def undo_calibration(
        self, step_id: int, chat: int, message: Mapping[str, Any]
    ) -> str | None:
        """The button under an announcement or in /tuning: take that step back."""
        if self.calibration is None:
            return t("toast.cal_gone")
        taken = await self.calibration.revert(step_id, "telegram")
        if not taken:
            return t("toast.cal_gone")
        row = taken[0]
        what = self._calibration_what(row.policy, row.scenario, row.camera)
        message_id = message.get("message_id")
        if isinstance(message_id, int):
            states = await self.calibration.states()
            state = states.get(row.key)
            with contextlib.suppress(TelegramError):
                await self.api.edit_message_text(
                    chat, message_id,
                    say.calibration_undone_text(what, state.step if state else 0,
                                                state.bar if state else None),
                )  # fmt: skip
        return t("toast.cal_undone")

    async def send_tuning(self, chat: int, *, thread: int | None) -> None:
        """/tuning: what the marks changed and is in force, each with a button back."""
        steps = await self.calibration.db.calibration_steps() if self.calibration else []
        active = [row for row in steps if row.active]
        latest: dict[tuple[str, str, str], Any] = {}
        for row in active:
            latest[row.key] = row  # the newest step of each key is the one in force
        rows = sorted(latest.values(), key=lambda r: r.id)
        if self.calibration is None or not self.calibration.enabled:
            await self.api.send_message(chat, t("cal.off"), thread_id=thread)
            return
        if not rows:
            text = t("cal.list_empty", marks=self.calibration.rules.marks)
            await self.api.send_message(chat, text, thread_id=thread)
            return
        items = [
            say.TuningItem(
                what=self._calibration_what(row.policy, row.scenario, row.camera),
                step=row.step_to, bar=row.bar, since=row.at, evidence=row.evidence,
            )
            for row in rows
        ]  # fmt: skip
        buttons = [
            {"text": t("kb.cal_undo_n", n=n), "callback_data": f"c:{row.id}:undo"}
            for n, row in enumerate(rows, start=1)
        ]
        await self.api.send_message(
            chat, say.tuning_text(items, now=self._clock()), thread_id=thread,
            reply_markup={"inline_keyboard": [buttons[i : i + 4]
                                              for i in range(0, len(buttons), 4)]},
        )  # fmt: skip

    # --- digest and status ---------------------------------------------------------------

    async def _digests(self) -> None:
        """The day's digest at `digest_at`, once per chat and day. The day is written down
        before the message goes, so a restart never sends it twice; a service that was
        down at that time sends it when it is back. One Telegram did not take (no
        connection, 429, 5xx) is tried again after a growing pause, at once when the poller
        hears Telegram again. Late or retried, only until `digest_until`."""
        minutes = self.tg.digest_minutes
        if minutes is None:
            return
        first, longest = DIGEST_RETRY_S
        delay = first
        while True:
            now = self._clock()
            midnight = _midnight(now)
            due = midnight + minutes * 60
            until = midnight + self.tg.digest_until_minutes * 60
            if now < due:
                await self._sleep(max(1.0, due - now))
                continue
            owed = False
            if now < until:
                for chat in self.tg.recipient_chats:
                    try:
                        await self.evening_digest(chat)
                    except Exception as exc:
                        await self._failed("digest", exc)
                    owed = owed or await self._digest_owed(chat, now)
            else:
                await self._digest_too_late(now)
            if owed:
                await self._pause(min(delay, max(1.0, until - now)))
                delay = min(delay * 2, longest)
                continue
            delay = first
            await self._sleep(max(60.0, midnight + 86400 + 60 - self._clock()))  # next day

    async def _digest_owed(self, chat: int, now: float) -> bool:
        """Today's digest for `chat` has not reached Telegram and may still go."""
        today = datetime.fromtimestamp(now).date().isoformat()
        return await self.db.get_meta(DIGEST_DAY_KEY.format(chat=chat)) == today + DIGEST_UNSENT

    async def _digest_too_late(self, now: float) -> None:
        """Past `digest_until`: a digest still owed is not sent any more; said once."""
        today = datetime.fromtimestamp(now).date().isoformat()
        for chat in self.tg.recipient_chats:
            if await self._digest_owed(chat, now):
                await self.db.set_meta(DIGEST_DAY_KEY.format(chat=chat), today)
                logger.warning(
                    "telegram: today's digest did not reach Telegram by %s; not sent",
                    self.tg.digest_until or "midnight",
                )

    async def evening_digest(self, chat: int) -> bool:
        """Today's digest for `chat` once: nothing when it was already sent today or has
        nothing that needs a look (only ordinary events, every alert answered). When
        Telegram did not take it, the day is marked `<day>:unsent` so that it may go again;
        a digest that may have arrived (the answer was lost after it went out) stays
        marked as sent: never twice."""
        now = self._clock()
        today = datetime.fromtimestamp(now).date().isoformat()
        key = DIGEST_DAY_KEY.format(chat=chat)
        if await self.db.get_meta(key) == today:
            return False
        await self.db.set_meta(key, today)  # before sending: never twice
        midnight = _midnight(now)
        minutes = self.tg.digest_minutes or 0
        # deep analysis may find something in last night's clips after yesterday's digest
        day = await self.day(chat, late_since=midnight - 86400 + minutes * 60)
        if not day.substance:
            return False
        text = say.day_digest_text(day, now=now, evening=True)
        try:
            await self.api.send_message(
                chat, text, thread_id=self._thread(chat, "digest"), silent=True, once=True
            )
        except TelegramError as exc:
            if exc.transient:  # Telegram never got it: it may go again (_digests)
                await self.db.set_meta(key, today + DIGEST_UNSENT)
            raise
        self.status.digests_sent += 1
        return True

    async def send_digest(self, chat: int, *, thread: int | None) -> bool:
        """Today so far, on request: always answered, also when nothing happened."""
        now = self._clock()
        day = await self.day(chat)
        await self.api.send_message(
            chat, say.day_digest_text(day, now=now, evening=False), thread_id=thread
        )
        self.status.digests_sent += 1
        return True

    def _deep_finding(self, row: EventRow) -> say.DigestItem | None:
        """What deep analysis (ADR-0019) flagged that the live judge did not: an alert
        level on an event that did not alert, as a digest item in its own words."""
        deep = row.deep or {}
        if deep.get("agreement") != "disputed" or row.state == EventState.confirmed.value:
            return None
        verdict = next((v for v in deep.get("verdicts") or [] if v.get("alert")), None)
        if verdict is None:
            return None
        policy = self._policy(verdict.get("policy"))
        title = self._level_title(policy, verdict.get("level")) + t("digest.second_look")
        description = deep.get("description") or said(verdict)
        return say.DigestItem(
            self.camera_name(row.camera), row.started_at, title,
            str(description) if description else None,
        )  # fmt: skip

    async def day(
        self, chat: int, *, since: float | None = None, late_since: float | None = None
    ) -> say.DayDigest:
        """Today (from local midnight, or `since`) for one chat, from the database. With
        `late_since`, what deep analysis flagged between then and `since` comes first."""
        now = self._clock()
        if since is None:
            since = (
                datetime.fromtimestamp(now)
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .timestamp()
            )
        rows = await self.db.list_events(since_ts=since, limit=MAX_DIGEST_EVENTS)
        alerted = await self.db.telegram_alerted_events(chat, since=since - 3600)
        day = say.DayDigest(since=since, events=len(rows))
        if late_since is not None and late_since < since:
            late = await self.db.list_events(since_ts=late_since, limit=MAX_DIGEST_EVENTS)
            for row in sorted(late, key=lambda r: r.started_at):
                flagged = self._deep_finding(row) if row.started_at <= since else None
                if flagged is not None and row.id not in alerted:
                    day.notable.append(flagged)
                    day.deep_found += 1
        for row in sorted(rows, key=lambda r: r.started_at):
            deep = row.deep or {}
            if deep:
                day.deep_checked += 1
                if deep.get("agreement") in ("disputed", "uncertain"):
                    day.deep_review += 1
            verdict = alerting_verdict(row.intent, row.policy)
            policy = self._policy(row.policy or verdict.get("policy"))
            review = (row.intent or {}).get("review")
            review = review if isinstance(review, Mapping) else {}
            if row.id in alerted:
                day.alerts += 1
                strong = say.incident_lines(
                    (row.intent or {}).get("incident"), camera_name=self.camera_name,
                    titles=lambda _label: "", now=now, limit=3, same_person_only=True,
                )  # fmt: skip
                if strong:
                    head = f"{say.clock(row.started_at, now=now)} {self.camera_name(row.camera)}"
                    parts = "; ".join(line.removeprefix("🔗 ") for line in strong)
                    day.incidents.append(t("incident.digest", parts=f"{head} ← {parts}"))
                if row.feedback == "up":
                    day.right += 1
                elif row.feedback == "down":
                    day.wrong += 1
                    found = reasons.BY_CODE.get(str(review.get("reason") or ""))
                    if found is not None:
                        day.reasons[found.short] += 1
                elif not review:
                    day.unanswered += 1
                    day.last_unanswered = (row.started_at, self.camera_name(row.camera))
                continue
            if row.state == EventState.confirmed.value:
                people = (row.intent or {}).get("people")
                counted = verdict.get("persons")
                persons = counted if isinstance(counted, int) else None
                lowered = digest_bound(row.intent)
                if lowered is not None and lowered.get("by") == "household":  # ADR-0037
                    title = self._scenario_title(policy, verdict.get("label"))  # not "critical"
                else:
                    title = self._level_title(policy, verdict.get("level"))
                if known_only(people if isinstance(people, Mapping) else None, persons):
                    title += ", " + say.who_line(people, persons, names=self.tg.names)
                if say.calibrated(row.intent) is not None:
                    title += t("digest.calibrated")
                elif lowered is not None:  # the household, a rule or a preference
                    title += t(DIGEST_LOWERED.get(str(lowered.get("by")), "digest.lowered"))
                # the deep look's words when there are some: more frames, plainer prose
                description = deep.get("description") or said(verdict)
                day.notable.append(
                    say.DigestItem(
                        self.camera_name(row.camera), row.started_at, title,
                        str(description) if description else None,
                    )
                )  # fmt: skip
                continue
            flagged = self._deep_finding(row)
            if flagged is not None:
                day.notable.append(flagged)
                day.deep_found += 1
            elif row.state == EventState.dismissed.value:
                day.ordinary[self._scenario_title(policy, verdict.get("label"))] += 1
            elif deep.get("verdicts") and not deep["verdicts"][0].get("abstained"):
                first = deep["verdicts"][0]  # judged by the deep look only
                day.ordinary[self._scenario_title(self._policy(first.get("policy")),
                                                  first.get("label"))] += 1  # fmt: skip
            else:
                day.unjudged += 1
                day.unjudged_why[unjudged_reason(row.summary)] += 1
        return day

    async def status_text(self) -> str:
        now = self._clock()
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = await self.db.list_events(since_ts=midnight.timestamp(), limit=MAX_DIGEST_EVENTS)
        per: dict[str, list[EventRow]] = {}
        for row in rows:
            per.setdefault(row.camera, []).append(row)
        cameras = [f.camera for f in self.config.clip_folders]
        cameras += sorted(c for c in per if c not in cameras)
        health: dict[str, CollectHealth] = {}
        for folder in self.config.clip_folders:  # what each camera's collector lost lately
            found = await asyncio.to_thread(collect_health, folder.path.expanduser(), now)
            if found is not None:
                health[folder.camera] = found
        today = [
            say.CameraToday(
                name=self.camera_name(camera),
                events=len(per.get(camera, [])),
                alerts=sum(1 for r in per.get(camera, []) if r.state == "confirmed"),
                last_at=max((r.started_at for r in per.get(camera, [])), default=None),
                not_kept=health[camera].not_kept if camera in health else 0,
                not_recording_since=(
                    health[camera].not_recording_since if camera in health else None
                ),
            )
            for camera in cameras
        ]
        last = await self.db.last_telegram_alert(None, tests=False)
        last_text = None
        latency = None
        if last is not None and last.event_id is not None:
            event = await self.db.get_event(last.event_id)
            if event is not None:
                timeline = (event.intent or {}).get("timeline")
                sent_at = last.data.get("sent_at")
                latency = say.latency_text(
                    timeline if isinstance(timeline, Mapping) else {},
                    sent_at=float(sent_at) if isinstance(sent_at, int | float) else None,
                )
                verdict = alerting_verdict(event.intent, event.policy)
                policy = self._policy(event.policy or verdict.get("policy"))
                level = self._level_title(policy, verdict.get("level"))
                phrase = said(verdict) or ""
                last_text = (
                    f"{say.clock(event.started_at, now=now)}, {self.camera_name(event.camera)}, "
                    f"{level}: {phrase}"
                ).rstrip(": ")
        quiet = None
        for chat in self.tg.recipient_chats[:1]:
            quiet = await self.quiet_until(chat)
        testing = self.test_mode.active()
        judged = sum(1 for r in rows if r.state in ("confirmed", "dismissed"))
        useful = await self._usefulness_lines(now)
        return say.status_text(
            now=now,
            judge=await self._judge_status() if self._judge_status else "?",
            judged=judged,
            unjudged=len(rows) - judged,
            cameras=today,
            last_alert=last_text,
            quiet_until=quiet,
            test_until=testing.until if testing is not None else None,
            latency=latency,
            judges=await self.judges_text(),
            useful=useful,
            storage=await asyncio.to_thread(archive_status.status_lines, self.config, now),
        )

    # --- who answers questions (ADR-0044) ---------------------------------------------------

    def _model_name(self, backend: str) -> str:
        try:
            endpoint = endpoint_for(self.config, VlmBackend(backend))
        except VlmUnavailableError:
            return "?"
        return escape(endpoint.model.rstrip("/").rsplit("/", 1)[-1])

    async def _chat_reply(self) -> tuple[str, dict[str, Any] | None]:
        """Who answers now, and the two buttons with the current one ticked; without a
        cloud section (or with questions off in the config) no buttons."""
        assistant = self._assistant
        name = chat_choice.cloud_name(self.config)
        backend = await assistant.backend() if assistant is not None else "none"
        if backend == "none":
            return t("chat.off"), None
        if backend == "cloud":
            cloud = self.config.understanding.vlm.cloud
            share = cloud is not None and cloud.share_identities
            text = t(
                "chat.state_cloud_names" if share else "chat.state_cloud",
                name=name, model=self._model_name("cloud"),
                vendor=cloud.vendor if cloud is not None else "?",
            )  # fmt: skip
            if cloud is not None and cloud.api == "anthropic":
                text += t("chat.falls_back")
            problem = await assistant.cloud_problem() if assistant is not None else None
            if problem is not None:
                why = (
                    t(f"chat.why.{problem.kind}")
                    if problem.kind in CHAT_WHY
                    else escape(str(problem)[:120])
                )
                text += "\n" + t("chat.cloud_unavailable", name=name, why=why)
        else:
            text = t("chat.state_local", model=self._model_name("local"))
        if name is None:
            return text + "\n" + t("chat.no_cloud"), None
        row = []
        for value, label in (("cloud", name), ("local", t("kb.chat_local"))):
            shown = t("kb.chat_current", name=label) if value == backend else label
            row.append({"text": shown, "callback_data": f"ch:{value}"})
        return text, {"inline_keyboard": [row]}

    async def chat_command(self, chat: int, *, thread: int | None) -> None:
        """/chat: who answers questions in plain words, Claude or the local model."""
        text, markup = await self._chat_reply()
        await self.api.send_message(chat, text, thread_id=thread, reply_markup=markup)

    async def chat_button(self, value: str, message: Mapping[str, Any]) -> str:
        """A tap on «Claude» or «Local»: stored at once, then the message says who answers."""
        assistant = self._assistant
        wanted = chat_choice.parse(value)
        name = chat_choice.cloud_name(self.config)
        if assistant is None or wanted is None or (wanted == "cloud" and name is None):
            return t("toast.gone")
        if await assistant.backend() == "none":
            return t("chat.off")
        await assistant.choose(wanted)
        chat = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")
        done = t("chat.now_cloud", name=name) if wanted == "cloud" else t("chat.now_local")
        if isinstance(chat, int) and isinstance(message_id, int):
            text, markup = await self._chat_reply()
            try:
                await self.api.edit_message_text(
                    chat, message_id, f"{done}\n{text}", reply_markup=markup
                )
            except TelegramError as exc:  # the choice is stored; only the words did not change
                await self._failed("chat button", exc)
        return done

    # --- the alarm (ADR-0047) ----------------------------------------------------------------

    def _alarm_cameras(self) -> str:
        assert self.alarm is not None
        return ", ".join(self.camera_name(c) for c in self.alarm.cameras)

    def _alarm_who(self, who: str) -> str:
        return escape(who) if who else t("alarm.someone")

    def _alarm_line(self) -> str:
        """The alarm in /status."""
        assert self.alarm is not None
        state = self.alarm.state
        if state.on:
            return t(
                "status.alarm_on", time=say.clock(state.since, now=self._clock()),
                who=self._alarm_who(state.by),
            )  # fmt: skip
        return t("status.alarm_off", cameras=self._alarm_cameras())

    def _alarm_failures(self, outcomes: list[Outcome]) -> list[str]:
        return [
            t("alarm.camera_failed", camera=self.camera_name(o.camera), why=o.error)
            for o in outcomes
            if o.error
        ]

    def _alarm_on_text(self, outcomes: list[Outcome]) -> str:
        assert self.alarm is not None
        state = self.alarm.state
        lines = [
            t(
                "alarm.on",
                who=self._alarm_who(state.by),
                time=say.clock(state.since, now=self._clock()),
                cameras=self._alarm_cameras(),
            )
        ]
        lines += self._alarm_failures(outcomes)
        if outcomes and not any(o.siren or o.light for o in outcomes):
            lines.append(t("alarm.nothing_worked"))
        return "\n".join(lines)

    def _alarm_off_text(self, outcomes: list[Outcome]) -> str:
        assert self.alarm is not None
        state = self.alarm.state
        minutes = max(1, round((state.off_at - state.since) / 60))
        lines = [
            t(
                "alarm.off",
                who=self._alarm_who(state.off_by),
                time=say.clock(state.off_at, now=self._clock()),
                minutes=minutes,
            )
        ]
        lines += self._alarm_failures(outcomes)
        return "\n".join(lines)

    @staticmethod
    def _alarm_off_markup() -> dict[str, Any]:
        return {"inline_keyboard": [[{"text": t("kb.alarm_off"), "callback_data": "al:off"}]]}

    def _alarm_chats(self, also: int | None = None) -> list[int]:
        chats = list(self.tg.recipient_chats)
        if also is not None and also not in chats:
            chats.append(also)
        return chats

    def _alarm_keep(self, chat: int, message_id: int) -> None:
        """A message with the off button, edited when the alarm goes off."""
        assert self.alarm is not None
        kept = self.alarm.state.messages.setdefault(str(chat), [])
        if message_id not in kept:
            kept.append(message_id)
        del kept[:-ALARM_MESSAGES_KEPT]

    async def _alarm_pin(self, chat: int, message_id: int) -> None:
        try:
            await self.api.pin_message(chat, message_id)
        except TelegramError as exc:  # the message and its button are there anyway
            await self._failed("alarm pin", exc)

    async def alarm_button(
        self, action: str, chat: int, message: Mapping[str, Any], sender: object
    ) -> str:
        """🚨 under an alert or in /status: asks first (✅ yes / cancel); ✅ switches the
        sirens and spotlights on, shows who and when to every recipient with ⏹ pinned; ⏹
        switches them off from any of those messages."""
        if self.alarm is None:
            return t("toast.gone")
        who = ""
        if isinstance(sender, Mapping) and isinstance(sender.get("first_name"), str):
            who = str(sender["first_name"])[:64]
        thread = message.get("message_thread_id")
        thread = thread if isinstance(thread, int) else None
        message_id = message.get("message_id")
        message_id = message_id if isinstance(message_id, int) else None
        if action == "ask":
            if self.alarm.on:
                sent = await self.api.send_message(
                    chat, self._alarm_on_text([]), thread_id=thread, reply_to=message_id,
                    reply_markup=self._alarm_off_markup(),
                )  # fmt: skip
                if isinstance(sent.get("message_id"), int):
                    self._alarm_keep(chat, int(sent["message_id"]))
                    await self.alarm.save()
                return t("alarm.toast_already_on")
            confirm = {"inline_keyboard": [[
                {"text": t("kb.alarm_yes"), "callback_data": "al:yes"},
                {"text": t("kb.alarm_cancel"), "callback_data": "al:no"},
            ]]}  # fmt: skip
            await self.api.send_message(
                chat, t("alarm.confirm", cameras=self._alarm_cameras()), thread_id=thread,
                reply_to=message_id, reply_markup=confirm,
            )  # fmt: skip
            return t("alarm.toast_confirm")
        if action == "no":
            if message_id is not None:
                with contextlib.suppress(TelegramError):
                    await self.api.edit_message_text(chat, message_id, t("alarm.cancelled"))
            return t("alarm.cancelled")
        if action == "yes":
            outcomes = await self.alarm.switch_on(who, chat)
            if outcomes is None:  # someone else was quicker
                if message_id is not None:
                    with contextlib.suppress(TelegramError):
                        await self.api.edit_message_text(
                            chat, message_id, self._alarm_on_text([]),
                            reply_markup=self._alarm_off_markup(),
                        )  # fmt: skip
                    self._alarm_keep(chat, message_id)
                    await self.alarm.save()
                return t("alarm.toast_already_on")
            await self._alarm_announce(chat, message_id, outcomes)
            report = self._alarm_report(outcomes)
            with contextlib.suppress(Exception):
                await self._emit("alarm.on", {"chat": chat, "cameras": report})
            worked = any(o.siren or o.light for o in outcomes)
            return t("alarm.toast_on") if worked else t("alarm.toast_failed")
        # off
        outcomes = await self.alarm.switch_off(who, chat)
        if outcomes is None:
            return t("alarm.toast_already_off")
        await self._alarm_settle(chat, outcomes)
        with contextlib.suppress(Exception):
            await self._emit("alarm.off", {"chat": chat, "cameras": self._alarm_report(outcomes)})
        return t("alarm.toast_off")

    @staticmethod
    def _alarm_report(outcomes: list[Outcome]) -> list[dict[str, Any]]:
        return [
            {"camera": o.camera, "siren": o.siren, "light": o.light, "error": o.error}
            for o in outcomes
        ]

    async def _alarm_announce(
        self, chat: int, message_id: int | None, outcomes: list[Outcome]
    ) -> None:
        """The alarm is on: the confirmation becomes the status, and every other recipient
        gets it too; each pinned, with ⏹."""
        assert self.alarm is not None
        text, markup = self._alarm_on_text(outcomes), self._alarm_off_markup()
        shown = False
        if message_id is not None:
            try:
                await self.api.edit_message_text(chat, message_id, text, reply_markup=markup)
                self._alarm_keep(chat, message_id)
                await self._alarm_pin(chat, message_id)
                shown = True
            except TelegramError as exc:
                await self._failed("alarm status", exc)
        for other in self._alarm_chats(chat):
            if other == chat and shown:
                continue
            try:
                sent = await self.api.send_message(
                    other, text, thread_id=self._thread(other, "alerts"), reply_markup=markup
                )
            except TelegramError as exc:
                await self._failed("alarm status", exc)
                continue
            if isinstance(sent.get("message_id"), int):
                self._alarm_keep(other, int(sent["message_id"]))
                await self._alarm_pin(other, int(sent["message_id"]))
        await self.alarm.save()

    async def _alarm_settle(self, chat: int, outcomes: list[Outcome]) -> None:
        """The alarm is off: every message with ⏹ says so (the button goes, the pin too),
        and the other recipients are told in a new message."""
        assert self.alarm is not None
        text = self._alarm_off_text(outcomes)
        for key, ids in self.alarm.state.messages.items():
            for message_id in ids:
                with contextlib.suppress(TelegramError, ValueError):
                    await self.api.edit_message_text(int(key), message_id, text)
                    await self.api.unpin_message(int(key), message_id)
        for other in self._alarm_chats(chat):
            if other == chat:
                continue
            try:
                await self.api.send_message(other, text, thread_id=self._thread(other, "alerts"))
            except TelegramError as exc:
                await self._failed("alarm off", exc)
        self.alarm.state.messages = {}
        await self.alarm.save()

    async def _alarm_remind(self, *, restarted: bool = False) -> None:
        """While on: every recipient, with ⏹ (quietly; after a restart, with a sound)."""
        assert self.alarm is not None
        state = self.alarm.state
        now = self._clock()
        minutes = max(1, round((now - state.since) / 60))
        text = t(
            "alarm.restarted" if restarted else "alarm.remind",
            time=say.clock(state.since, now=now), who=self._alarm_who(state.by), minutes=minutes,
        )  # fmt: skip
        for chat in self._alarm_chats(state.chat):
            try:
                sent = await self.api.send_message(
                    chat, text, thread_id=self._thread(chat, "alerts"),
                    reply_markup=self._alarm_off_markup(), silent=not restarted,
                )  # fmt: skip
            except TelegramError as exc:
                await self._failed("alarm reminder", exc)
                continue
            if isinstance(sent.get("message_id"), int):
                self._alarm_keep(chat, int(sent["message_id"]))
        state.reminded_at = now
        await self.alarm.save()

    async def alarm_tick(self) -> None:
        """While on: the cameras told again every `alarm.keep_on_every`, the reminder every
        `alarm.remind_every`."""
        alarm = self.alarm
        if alarm is None or not alarm.on:
            return
        now = self._clock()
        if now - alarm.state.kept_at >= self.config.alarm.keep_on_every_s:
            await alarm.keep_on()
        if now - alarm.state.reminded_at >= self.config.alarm.remind_every_s:
            await self._alarm_remind()

    async def alarm_resume(self) -> None:
        """At start: an alarm left on is on again on the cameras, and said so with ⏹."""
        alarm = self.alarm
        if alarm is None:
            return
        await alarm.load()
        if alarm.on:
            await alarm.keep_on()
            await self._alarm_remind(restarted=True)

    async def _alarm_loop(self) -> None:
        try:
            await self.alarm_resume()
        except Exception as exc:  # the loop survives anything
            await self._failed("alarm", exc)
        while True:
            await self._sleep(ALARM_TICK_S)
            try:
                await self.alarm_tick()
            except Exception as exc:
                await self._failed("alarm", exc)

    # --- vacation (ADR-0035) ----------------------------------------------------------------

    def _vacation_reply(self) -> tuple[str, dict[str, Any]]:
        vacation = archive_status.vacation_of(self.config)
        now = self._clock()
        if vacation is None:
            text, action = t("vacation.state_off"), "on"
        else:
            since = say.clock(vacation.since, now=now) if vacation.since > 0 else "?"
            text, action = t("vacation.state_on", since=since), "off"
        markup = {"inline_keyboard": [[{"text": t(f"kb.vacation_{action}"),
                                        "callback_data": f"v:{action}"}]]}  # fmt: skip
        return text, markup

    async def vacation_command(self, chat: int, rest: str, *, thread: int | None) -> None:
        """/vacation [on|off]: keep everything while away (vidette.vacation)."""
        word = rest.strip().lower()
        path = vacation_path(self.config.storage.database)
        if word in VACATION_ON_WORDS or word in QUIET_OFF_WORDS:
            on = word in VACATION_ON_WORDS
            await asyncio.to_thread(set_vacation, path, on, by="telegram")
            await self.api.send_message(
                chat, t("vacation.on" if on else "vacation.off"), thread_id=thread
            )
            return
        text, markup = self._vacation_reply()
        await self.api.send_message(chat, text, thread_id=thread, reply_markup=markup)

    async def vacation_button(self, on: bool, message: Mapping[str, Any]) -> str:
        path = vacation_path(self.config.storage.database)
        await asyncio.to_thread(set_vacation, path, on, by="telegram")
        chat = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")
        if isinstance(chat, int) and isinstance(message_id, int):
            text, markup = self._vacation_reply()
            text = f"{t('vacation.on' if on else 'vacation.off')}\n{text}"
            try:
                await self.api.edit_message_text(chat, message_id, text, reply_markup=markup)
            except TelegramError as exc:  # the switch is set; only the words did not change
                await self._failed("vacation button", exc)
        return t("toast.vacation_on" if on else "toast.vacation_off")

    async def _usefulness_lines(self, now: float) -> list[str]:
        """/status: the useful rate of the rated alerts, 24 h and 7 d (ADR-0033)."""
        week_ago, day_ago = now - 7 * 86400, now - 86400
        rated = usefulness.rated_events(await self.db.feedback_events(since_ts=week_ago))
        recent = await self.db.list_events(since_ts=day_ago, limit=MAX_DIGEST_EVENTS)
        lowered = sum(
            1 for r in recent if r.state == "confirmed" and digest_bound(r.intent) is not None
        )
        policies = {p.name: p for p in self.config.policies}

        def title(scenario: str) -> str:
            for policy in policies.values():
                if policy.scenario_level(scenario) is not None:
                    return self._scenario_title(policy, scenario)
            return scenario

        return say.usefulness_lines(
            usefulness.tally(rated, since=day_ago), usefulness.tally(rated, since=week_ago),
            camera_name=self.camera_name, scenario_title=title, lowered=lowered,
        )  # fmt: skip
