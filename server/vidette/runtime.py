"""Application runtime: owns and wires every subsystem.

Boot sequence (FastAPI lifespan calls start/stop):
1. Database.connect (migrations).
2. With `workers=True`: NotificationDispatcher and MqttPublisher (both no-ops without
   configured rules / broker), the EventIntake (incidents → event rows), the verdict
   worker (with calibration from 👍/👎, ADR-0020), the Telegram bot when
   `notifications.telegram` is set (ADR-0013), then the
   Frigate source when `frigate:` is configured and the clip folders (ADR-0010).
   Frigate or its broker being unreachable never blocks boot: the source retries with
   backoff and reports through system events and /api/v1/system.
3. stop() reverses in order; every subsystem stop is awaited and exception-contained.

Since v0.2 (ADR-0009) Vidette opens no camera connection, records nothing and runs no
detector: incidents arrive from Frigate. The v0.1 recorder, gateway manager, keep-warm
holders and cascade pipeline are frozen at tag `nvr-core`.

System events flow two ways on purpose: persisted via Database.add_system_event (the
audit trail the API serves) and published on the in-process bus (what the notification
dispatcher and the WebSocket feed consume). `emit()` is the single helper that does both.

Environment (documented in docs/configuration.md):
  VIDETTE_CONFIG       config file path         (default /config/vidette.yaml)
  VIDETTE_WEB_DIST     built web app dir

A missing config file is not an error: it boots with VidetteConfig() defaults so the
first-run wizard has an API to talk to (wizard-mode).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from vidette.alarm import Alarm
from vidette.archive.worker import ArchiveWorker
from vidette.auth.service import AuthService
from vidette.calibration.service import Calibrator
from vidette.cameraai.watcher import CameraAiWatcher
from vidette.cameras.service import CameraService
from vidette.clipfolder import ClipFolderSource
from vidette.core.config import (
    ASK_HARD_STOP_TIMES,
    ClipFolderConfig,
    VidetteConfig,
    VlmBackend,
    load_config,
)
from vidette.core.events import InProcessEventBus
from vidette.db import Database
from vidette.deep.analyst import DeepAnalyst
from vidette.deep.worker import DeepWorker
from vidette.events.intake import EventIntake
from vidette.frigate.client import FrigateClient
from vidette.frigate.source import FrigateSource
from vidette.incident.service import IncidentService
from vidette.notify.apprise_channel import AppriseNotifier
from vidette.notify.dispatcher import NotificationDispatcher
from vidette.notify.mqtt import MqttPublisher
from vidette.notify.webhook import WebhookNotifier
from vidette.notify.webpush import WebPushNotifier
from vidette.people.check import CheckSettings, PeopleCheck
from vidette.people.engine import EngineUnavailableError, FaceEngine
from vidette.people.identities import IdentityError, IdentityStore
from vidette.people.merge import merge_pass
from vidette.people.models import ModelError
from vidette.people.recurrence import with_recurrence
from vidette.people.setup import engine_for, identities_for, merge_settings_for, store_for
from vidette.people.store import PeopleStore, StoreError
from vidette.preferences.memory import PreferenceMemory
from vidette.presence.service import PresenceService
from vidette.telegram import i18n
from vidette.telegram.i18n import t
from vidette.telegram.service import TelegramService
from vidette.testmode import TestMode
from vidette.triage.service import Triager
from vidette.verdicts.base import Judge
from vidette.verdicts.routed import RoutedJudge, routed
from vidette.verdicts.vlm import vlm_judge
from vidette.verdicts.worker import VerdictWorker
from vidette.vlm.budget import KeyedLedger, MetaLedger
from vidette.vlm.client import VisionClient
from vidette.vlm.clients import make_client
from vidette.vlm.endpoint import (
    BACKEND_META_KEY,
    VlmEndpoint,
    VlmUnavailableError,
    effective_backend,
    endpoint_for,
    parse_choice,
)
from vidette.vlm.gate import SlotGate
from vidette.vlm.softcap import CloudSwitch, SwitchedLedger, hhmm

logger = logging.getLogger(__name__)


def default_config_path() -> Path:
    return Path(os.environ.get("VIDETTE_CONFIG", "/config/vidette.yaml"))


class AppRuntime:
    def __init__(
        self,
        config: VidetteConfig,
        *,
        config_warnings: list[str] | None = None,
        config_path: Path | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.config_warnings = list(config_warnings or [])
        if config.notifications.telegram is not None:  # the bot's language, process-wide
            i18n.use(config.notifications.telegram.language)
        self.db = Database(config.storage.database)
        self.auth = AuthService(self.db, config.server.auth.mode)
        self.bus = InProcessEventBus()
        self.notifier = NotificationDispatcher(
            config,
            self.bus,
            emit=self.emit,
            base_url=config.server.base_url,
            notifiers={
                "webhook": WebhookNotifier(),
                "apprise": AppriseNotifier(),
                "webpush": WebPushNotifier(self.db),
            },
        )
        self.mqtt = MqttPublisher(config, self.bus, emit=self.emit)
        self.frigate_source: FrigateSource | None = None
        self.frigate_client: FrigateClient | None = None
        if config.frigate is not None:
            self.frigate_source = FrigateSource(config.frigate, self.bus, emit=self.emit)
            self.frigate_client = FrigateClient(config.frigate.url)
        self.clip_folders: ClipFolderSource | None = None
        if config.clip_folders:
            self.clip_folders = ClipFolderSource(
                config.clip_folders, self.bus, self.db, emit=self.emit
            )
        self.intake = EventIntake(
            self.db,
            self.bus,
            media_dir=config.storage.media_dir,
            snapshots=self.frigate_client,
        )
        # cameras added from the web app: their recorders and folders (vidette.cameras)
        self.cameras = CameraService(
            config,
            self.db,
            emit=self.emit,
            config_path=config_path,
            add_folder=self.add_clip_folder,
            remove_folder=self.remove_clip_folder,
        )
        # the paid model's daily cap as a question, and its off switch (ADR-0028)
        cloud = config.understanding.vlm.cloud
        cap = cloud.max_usd_per_day if cloud is not None else None
        self.cloud_switch = CloudSwitch(
            self.db,
            model=cloud.resolved_model if cloud is not None else "",
            cap=cap,
            hard_stop=cap * ASK_HARD_STOP_TIMES if cap is not None else None,
            asks=config.asks_over_budget,
        )
        self.vlm_ledger = SwitchedLedger(MetaLedger(self.db), self.cloud_switch)
        # `/test` in the bot: for a while the household counts as strangers (vidette.testmode)
        self.test_mode = TestMode(self.db)
        self._vlm_clients: list[VisionClient] = []
        self._incident_clients: list[VisionClient] = []  # one per backend (ADR-0023)
        # one model slot per server for everything in this process (ADR-0019)
        self._gates: dict[str, SlotGate] = {}
        self.routed: RoutedJudge | None = None  # local filters, cloud judges (ADR-0026)
        self.people_store: PeopleStore | None = None
        self.face_engine: FaceEngine | None = None
        self.people_check: PeopleCheck | None = None
        self.people_error: str | None = None
        self.identities: IdentityStore | None = None  # people.track_unknown (ADR-0014)
        if config.people.enabled:
            self._setup_people()
        # 👍/👎 change who is woken (ADR-0020): steps stored in the database, never the config
        self.calibration = Calibrator(config, self.db, emit=self.emit)
        # the pre-filter in front of the judge (ADR-0021): never downloads its model
        self.triage: Triager | None = None
        if config.understanding.triage.enabled:
            self.triage = Triager.from_config(
                config.understanding.triage, models_dir=config.people.models_dir
            )
            if self.triage.error is not None:
                self.config_warnings.append(
                    f"understanding.triage: {self.triage.error}; clips are ordered but none "
                    "is skipped until the detector loads (`vidette triage models`)"
                )
        # what happened across cameras (ADR-0022): incident mode and the links
        self.incidents: IncidentService | None = None
        if config.incident.enabled:
            self.incidents = IncidentService(
                config, self.db, self.bus,
                detector=self.triage.detector if self.triage is not None else None,
                work_dir=config.storage.media_dir, model=self._incident_model,
            )  # fmt: skip
        # a person who stands still near the house (ADR-0051): the pre-filter's detector
        # on the camera's ring after a clip with a person
        self.presence: PresenceService | None = None
        if config.presence.cameras:
            detector = self.triage.detector if self.triage is not None else None
            if detector is None:
                self.config_warnings.append(
                    "presence: the pre-filter's detector is not loaded, so nobody standing "
                    "still is watched (`vidette triage models`)"
                )
            else:
                self.presence = PresenceService(config, detector)
                self.config_warnings += self.presence.problems()
        # the cameras' own detectors as evidence (ADR-0024): asked only when configured
        self.camera_ai: CameraAiWatcher | None = None
        if config.understanding.camera_ai.cameras:
            self.camera_ai = CameraAiWatcher(config.understanding.camera_ai, emit=self.emit)
        # what the household finds useful, from its ratings (ADR-0033): examples per camera
        self.preferences = PreferenceMemory(config, self.db, names=self._private_words)
        self.verdicts = VerdictWorker(
            config,
            self.bus,
            self.db,
            emit=self.emit,
            backend=self.vlm_backend,
            judges=lambda backend: with_recurrence(self._make_judge(backend), self.config),
            frames=self.frigate_client,
            media_dir=config.storage.media_dir,
            people=self.people_check,
            calibration=self.calibration,
            triage=self.triage,
            slot_idle=self._slot_idle,
            incidents=self.incidents,
            camera_ai=self.camera_ai,
            preferences=self.preferences,
            test_mode=self.test_mode,
            second_look=self._make_second_look(),
            presence=self.presence,
        )
        self.telegram: TelegramService | None = None
        # the cameras' sirens and spotlights, switched from the bot (ADR-0047)
        self.alarm: Alarm | None = None
        telegram = config.notifications.telegram
        if telegram is not None and telegram.enabled:
            self.alarm = Alarm.from_config(config, self.db)
            self.telegram = TelegramService(
                config,
                self.db,
                self.bus,
                emit=self.emit,
                people_store=self.people_store,
                face_engine=self.face_engine,
                identities=self.identities,
                judge_status=self.judge_line,
                gate_for=self.gate_for,
                calibration=self.calibration,
                incidents=self.incidents,
                cloud=self.cloud_switch,
                preferences=self.preferences,
                config_path=config_path,
                test_mode=self.test_mode,
                ledger=self.vlm_ledger,  # the assistant's cloud spend counts in the judge's day
                alarm=self.alarm,
            )
        self.deep: DeepWorker | None = None
        if config.understanding.deep.enabled:
            self.deep = self._make_deep()
        # the encrypted off-site copy of the clips, at night (ADR-0035)
        self.archive: ArchiveWorker | None = None
        if config.archive.enabled:
            self.archive = ArchiveWorker(
                config, emit=self.emit,
                tell=self.telegram.archive_failing if self.telegram is not None else None,
            )  # fmt: skip
        self._merge_task: asyncio.Task[None] | None = None
        self._workers_started = False

    def _private_words(self) -> list[str]:
        """Names and plates a judge must not learn from the household's examples
        (ADR-0033): enrolled people, named identities, the household vehicles' plates."""
        words: list[str] = []
        if self.people_store is not None:
            words += [p.name for p in self.people_store.people() if p.name]
        if self.identities is not None:
            words += [r.name for r in self.identities.entries() if r.name]
        words += [v.plate for v in self.config.understanding.household.vehicles if v.plate]
        return words

    async def judge_line(self) -> str:
        """The judge in one line for people (the bot's /status)."""
        backend = await self.vlm_backend()
        if backend is VlmBackend.none:
            return t("judge.off")
        endpoint = endpoint_for(self.config, backend)
        status = self.verdicts.status
        model = endpoint.model.rstrip("/").rsplit("/", 1)[-1]
        line = t(
            "judge.line", backend=backend.value, model=model, judged=status.judged,
            skipped=status.skipped_old,
        )  # fmt: skip
        if self.triage is not None:
            seen = self.triage.line()
            line += t(
                "judge.triage", now=seen["now"], later=seen["later"], skip=seen["skip"],
                expired=status.later_expired,
            )  # fmt: skip
        line += await self._cloud_line(backend)
        line += await self._paid_line()
        if status.last_error:
            line += t("judge.error", error=status.last_error[:80])
        return line

    async def _cloud_line(self, backend: VlmBackend) -> str:
        """The cloud judge of the candidates (ADR-0026, ADR-0027), today: calls, estimated
        spend, how often it could not answer since the start, and with both judging the
        local model's second opinions; "" when nothing is routed."""
        cloud = self.config.understanding.vlm.cloud
        route = self.config.understanding.judge
        if backend is not VlmBackend.local or not route.two_judges or cloud is None:
            return ""
        today = await self.vlm_ledger.today(VlmBackend.cloud.value)
        usd = f"${today.usd:.2f}" if cloud.prices.is_set else t("judge.cloud_usd_unknown")
        line = t(
            "judge.cloud", model=cloud.resolved_model, calls=today.calls, usd=usd,
        )  # fmt: skip
        if route.mode == "compare":
            worker = self.verdicts.status
            line += t("judge.compare", decides=t(f"judge.decides.{route.decides}"))
            line += t(
                "judge.second", given=worker.second_given, missed=worker.second_missed,
                waiting=self.verdicts.second_backlog,
            )  # fmt: skip
        status = self.routed.status if self.routed is not None else None
        if status is not None and status.fallbacks:
            line += t(
                "judge.cloud_fallbacks", n=status.fallbacks,
                why=(status.last_failure or "")[:80],
            )  # fmt: skip
        return line

    async def _paid_line(self) -> str:
        """The paid model switched off, or over its daily cap today (ADR-0028); "" else."""
        switch = self.cloud_switch
        now = time.time()
        off = switch.off
        if off is not None:
            at = off.get("at")
            return t("judge.paid_off", time=hhmm(float(at), now) if isinstance(at, int | float)
                     else "?")  # fmt: skip
        question = switch.question()
        if question is None:
            return ""
        usd = (await self.vlm_ledger.today(VlmBackend.cloud.value)).usd
        key = "judge.paid_go" if question.answer == "continue" else "judge.paid_asked"
        return t(key, usd=f"{usd:.2f}", cap=f"{question.cap:.2f}", hard=f"{question.hard_stop:.2f}")

    # --- known people --------------------------------------------------------------------

    def _setup_people(self) -> None:
        """The store and the engine; never downloads (`vidette people models` does).
        Anything missing becomes a config warning and the People page says why."""
        people = self.config.people
        try:
            self.people_store = store_for(people)
        except StoreError as exc:
            self.people_error = str(exc)
        else:
            try:
                self.face_engine = engine_for(people, download=False)
            except (ModelError, EngineUnavailableError) as exc:
                self.people_error = str(exc)
            else:
                if people.track_unknown:
                    try:
                        self.identities = identities_for(people)
                    except IdentityError as exc:
                        self.config_warnings.append(f"people.identities: {exc}")
                self.people_check = PeopleCheck(
                    self.people_store,
                    self.face_engine,
                    CheckSettings(
                        fps=people.frames_per_second,
                        max_frames=people.max_frames,
                        extra_fps=people.extra_fps,
                        extra_frames=people.extra_frames,
                    ),
                    self.identities,
                )
        if self.people_error is not None:
            self.config_warnings.append(f"people: {self.people_error}")

    # --- the VLM judge -----------------------------------------------------------------

    async def vlm_backend(self) -> VlmBackend:
        """The System page's stored choice if still available, else the config's; the
        local model while the paid one is switched off (ADR-0028)."""
        stored = parse_choice(await self.db.get_meta(BACKEND_META_KEY))
        backend = effective_backend(self.config, stored)
        if backend is VlmBackend.cloud and self.cloud_switch.off is not None:
            return VlmBackend.local
        return backend

    def _slot_idle(self, backend: VlmBackend) -> bool:
        """Whether the judge's model slot is free (the pre-filter's `later` clips)."""
        try:
            endpoint = endpoint_for(self.config, backend)
        except VlmUnavailableError:
            return False
        return self.gate_for(endpoint).idle

    def gate_for(self, endpoint: VlmEndpoint) -> SlotGate:
        """The shared slot of one model server (vidette.vlm.gate)."""
        return self._gates.setdefault(endpoint.base_url, SlotGate())

    async def _incident_model(self) -> VisionClient | None:
        """The judge's model for the incident links' second opinion (ADR-0023): the same
        backend, budget and shared slot as the judge; None when none is chosen."""
        backend = await self.vlm_backend()
        if backend is VlmBackend.none:
            return None
        try:
            endpoint = endpoint_for(self.config, backend)
        except VlmUnavailableError:
            return None
        for client in self._incident_clients:
            if client.endpoint == endpoint:
                return client
        client = make_client(endpoint, ledger=self.vlm_ledger, gate=self.gate_for(endpoint))
        self._incident_clients.append(client)
        self._vlm_clients.append(client)
        return client

    def _make_judge(self, backend: VlmBackend) -> Judge:
        """The judge for the chosen backend; with `understanding.judge.mode` cloud or
        compare and the local model chosen, the local and the cloud one routed by the
        pre-filter (vidette.verdicts.routed)."""
        judge = routed(self.config, backend, self._vlm_judge)
        if isinstance(judge, RoutedJudge):
            self.routed = judge
        return judge

    def _vlm_judge(self, backend: VlmBackend) -> Judge:
        endpoint = endpoint_for(self.config, backend)
        client = make_client(endpoint, ledger=self.vlm_ledger, gate=self.gate_for(endpoint))
        self._vlm_clients.append(client)
        return vlm_judge(self.config, backend, client)

    def _make_second_look(self) -> Judge | None:
        """A stronger cloud model's look at an alert (ADR-0042): the cloud's key, limits
        and budget gate, its own model and prices, its calls counted apart."""
        settings = self.config.understanding.judge.second_look
        if settings is None or self.config.understanding.vlm.cloud is None:
            return None
        endpoint = dataclasses.replace(
            endpoint_for(self.config, VlmBackend.cloud),
            model=settings.model, prices=settings.prices,
        )  # fmt: skip
        client = make_client(
            endpoint, ledger=KeyedLedger(self.vlm_ledger, "second-"),
            gate=self.gate_for(endpoint),
        )  # fmt: skip
        self._vlm_clients.append(client)
        return vlm_judge(self.config, VlmBackend.cloud, client)

    def _make_deep(self) -> DeepWorker:
        """Deep analysis (ADR-0019) on the judge's own endpoint, its calls counted apart."""
        deep = self.config.understanding.deep
        vlm = self.config.understanding.vlm
        endpoint = dataclasses.replace(
            endpoint_for(self.config, VlmBackend(deep.backend)),
            max_output_tokens=deep.max_output_tokens,
            # the clip cap, when set, is the real limit; the calls budget only stops a runaway
            max_calls_per_day=(deep.max_clips_per_day or 2000) * 8,
        )
        client = make_client(endpoint, ledger=KeyedLedger(self.vlm_ledger, "deep-"))
        self._vlm_clients.append(client)
        analyst = DeepAnalyst(
            client,
            frames=deep.frames,
            frames_per_call=deep.frames_per_call or min(deep.frames, 8),
            language=deep.language or vlm.language,
        )
        return DeepWorker(
            self.config,
            self.db,
            analyst,
            self.gate_for(endpoint),
            media_dir=self.config.storage.media_dir,
            emit=self.emit,
            endpoint=endpoint,
            live_busy=lambda: (
                self.verdicts.working
                or self.verdicts.urgent > 0
                or self.verdicts.second_backlog > 0
            ),
        )

    async def _identity_merges(self) -> None:
        """The merge pass (ADR-0018) after new sightings, at most every `merge.every`;
        a failure is logged and tried again next time, never stops anything else."""
        assert self.identities is not None
        store = self.identities
        settings = self.config.people.identities.merge
        seen = -1
        while True:
            try:
                newest = await asyncio.to_thread(store.last_sighting_id)
                if newest != seen:
                    plan, applied = await asyncio.to_thread(
                        merge_pass, store, merge_settings_for(self.config.people)
                    )
                    seen = newest
                    if applied.merged:
                        await self.emit(
                            "identities.merged",
                            {"run": applied.run, "merges": applied.merged,
                             "groups": len(plan.groups)},
                        )  # fmt: skip
            except Exception:
                logger.exception("identity merge pass failed")
            await asyncio.sleep(settings.every_s)

    @classmethod
    def from_environment(cls) -> AppRuntime:
        path = default_config_path()
        if path.exists():
            config, warnings = load_config(path)
        else:
            config = VidetteConfig()
            warnings = [
                f"config file {path} not found, starting with defaults; "
                "create it from deploy/config.example.yaml"
            ]
        return cls(config, config_warnings=warnings, config_path=path if path.exists() else None)

    # --- clip folders that come and go (cameras added from the web app) ------------------

    def add_clip_folder(self, folder: ClipFolderConfig) -> None:
        """Watch one more clip folder. The source shares the config's own list, so every
        subsystem that reads `config.clip_folders` sees the camera from now on."""
        if self.clip_folders is None:
            self.clip_folders = ClipFolderSource(
                self.config.clip_folders, self.bus, self.db, emit=self.emit
            )
            if self._workers_started:
                self.clip_folders.start()
        self.clip_folders.add(folder)
        self.config_warnings = [
            w for w in self.config_warnings if not w.startswith("no incident source")
        ]

    async def remove_clip_folder(self, path: Path) -> None:
        if self.clip_folders is not None:
            await self.clip_folders.remove(path)

    # --- system events -------------------------------------------------------------------

    @staticmethod
    def _bus_topic(kind: str) -> str | None:
        """Map a system-event kind to its bus topic.

        Everything operational lives under `system.*` so the documented notification rule
        patterns match (`frigate.unavailable` → `system.frigate.unavailable`).
        Delivery-failure kinds (`notify.*`) are persisted but never published: a failing
        webhook matched by a `system.*` rule would otherwise notify about its own failure,
        forever.
        """
        if kind.startswith("notify."):
            return None
        if kind.startswith(("event.", "system.")):
            return kind
        return f"system.{kind}"

    async def emit(self, kind: str, payload: dict[str, Any]) -> None:
        """Persist a system event AND publish it on the bus (notifications, live feeds)."""
        try:
            await self.db.add_system_event(kind, payload)
        except Exception:
            logger.exception("failed to persist system event %s", kind)
        topic = self._bus_topic(kind)
        if topic is not None:
            await self.bus.publish(topic, payload)

    # --- lifecycle -------------------------------------------------------------------------

    async def start(self, *, workers: bool = True) -> None:
        await self.db.connect()
        await self.cloud_switch.load()  # the paid model's off switch survives restarts
        await self.test_mode.load()  # so does a test going on (`/test`)
        await self.cameras.load()  # their folders join the incident sources
        if not workers:
            return
        try:
            self.config.storage.media_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            detail = (
                f"media dir {self.config.storage.media_dir} is not writable: {exc} — "
                "event snapshots cannot be cached until it is fixed"
            )
            logger.error(detail)
            self.config_warnings.append(detail)
            await self.emit(
                "storage.media_dir_unavailable",
                {"media_dir": str(self.config.storage.media_dir), "error": str(exc)},
            )
        self.notifier.start()  # sync: spawns one consumer task per notification rule
        self.mqtt.start()  # sync too; no-op unless integrations.mqtt.enabled
        self.intake.start()  # incidents → event rows, state observed
        if self.camera_ai is not None:
            self.camera_ai.start()  # the cameras' own detectors, asked every second
        if self.incidents is not None:
            self.incidents.start()  # alerts → incident mode and links (ADR-0022)
        if self.presence is not None:
            self.presence.start()  # clips with a person → a watch of the ring (ADR-0051)
        self.verdicts.start()  # closed incidents → confirmed / dismissed (VLM judge)
        if self.telegram is not None:
            self.telegram.start()  # alerts, digests, commands and buttons (ADR-0013)
        if self.frigate_source is not None:
            self.frigate_source.start()  # last: consumers above are subscribed already
        if self.clip_folders is not None:
            self.clip_folders.start()
        await self.cameras.start()  # one recorder per camera added from the web app
        if self.deep is not None:
            self.deep.start()  # deep analysis: the night window, one request at a time
        if self.archive is not None:
            self.archive.start()  # the off-site copy: the night window, at a capped rate
        if self.identities is not None and self.config.people.identities.merge.auto:
            self._merge_task = asyncio.create_task(self._identity_merges(), name="merge")
        self._workers_started = True

    async def stop(self) -> None:
        stops: list[tuple[str, Callable[[], Awaitable[None]]]] = []
        merge, self._merge_task = self._merge_task, None
        if merge is not None:
            merge.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await merge
        stops.append(("camera recorders", self.cameras.stop))
        if self.deep is not None:
            stops.append(("deep analysis", self.deep.stop))
        if self.archive is not None:
            stops.append(("archive", self.archive.stop))
        if self.camera_ai is not None:
            stops.append(("camera AI", self.camera_ai.stop))
        if self.clip_folders is not None:
            stops.append(("clip folders", self.clip_folders.stop))
        if self.frigate_source is not None:
            stops.append(("frigate source", self.frigate_source.stop))
        if self.telegram is not None:
            stops.append(("telegram", self.telegram.stop))
        if self.alarm is not None:
            stops.append(("alarm", self.alarm.aclose))
        if self.incidents is not None:
            stops.append(("incidents", self.incidents.stop))
        if self.presence is not None:
            stops.append(("presence watch", self.presence.stop))
        stops += [
            ("verdicts", self.verdicts.stop),
            ("intake", self.intake.stop),
            ("mqtt", self.mqtt.stop),
            ("notifier", self.notifier.stop),
        ]
        if self.frigate_client is not None:
            stops.append(("frigate client", self.frigate_client.aclose))
        stops += [(f"vlm client {n}", c.aclose) for n, c in enumerate(self._vlm_clients)]
        for name, stop in stops:
            try:
                await stop()
            except Exception:
                logger.exception("stopping %s failed", name)
        self._workers_started = False
        await self.db.close()
