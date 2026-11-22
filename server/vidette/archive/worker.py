"""The archive inside `vidette serve` (ADR-0035): once a night in `archive.window`, every
`vacation_every` on vacation, and early, any time, when a clip folder is close to its cap
or its disk to the floor (ADR-0039, archive/pressure.py); the run itself (files, age,
ssh) in a thread.

A run that ended on an error or on failures in a row is tried again 15 minutes later
while the window lasts; a run stopped by the window or by the target's `min_free` waits
for the next night. An early run comes at most every `archive.early.every` (from the
last run's start, whoever started it) and never while another run holds the lock.
Whatever happens here never touches the live path: every failure is logged and becomes
one system event per run, and the owner is told once a day (`tell`, the bot).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from vidette.archive.engine import Archiver, RunReport, read_state, state_dir
from vidette.archive.pressure import Pressure, pressures
from vidette.archive.target import ArchiveError
from vidette.core.config import VidetteConfig, in_window, window_minutes
from vidette.paths import write_private
from vidette.units import parse_duration
from vidette.vacation import read_vacation, vacation_path

logger = logging.getLogger(__name__)

EmitCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
TellCallback = Callable[[str], Awaitable[None]]  # one line to the owner; raises if not sent
CHECK_EVERY_S = 60.0
RETRY_AFTER_S = 900.0
TOLD_FILE = "archive-told.json"  # the day the owner was last told the archive fails


def window_start(config: VidetteConfig, now: float) -> float | None:
    """When the window that is open now opened (None: it is closed)."""
    window = window_minutes(config.archive.window, "archive.window")
    local = datetime.fromtimestamp(now)
    minute = local.hour * 60 + local.minute
    if not in_window(window, minute):
        return None
    start = local.replace(hour=window[0] // 60, minute=window[0] % 60, second=0, microsecond=0)
    if minute < window[0]:  # a window across midnight that opened yesterday
        start -= timedelta(days=1)
    return start.timestamp()


def due(config: VidetteConfig, now: float, state: dict[str, Any]) -> bool:
    """Is a run due now? (Pure: the state file's last start and outcome.)"""
    started = state.get("started")
    last_start = float(started) if isinstance(started, int | float) else 0.0
    if read_vacation(vacation_path(config.storage.database)) is not None:
        return now - last_start >= parse_duration(config.archive.vacation_every)
    opened = window_start(config, now)
    if opened is None:
        return False
    if last_start < opened:
        return True
    last = state.get("last")
    if not isinstance(last, dict):
        return False
    failed = last.get("error") or "failures in a row" in str(last.get("stopped") or "")
    return bool(failed) and now - last_start >= RETRY_AFTER_S


def early_due(config: VidetteConfig, now: float, state: dict[str, Any]) -> bool:
    """May an early run start now? (Pure: the state file's last start.) The folders are
    measured only when it may."""
    if not config.archive.early.enabled:
        return False
    started = state.get("started")
    last_start = float(started) if isinstance(started, int | float) else 0.0
    return now - last_start >= parse_duration(config.archive.early.every)


def _told_day(config: VidetteConfig) -> str | None:
    try:
        data = json.loads((state_dir(config) / TOLD_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return str(data.get("day")) if isinstance(data, dict) else None


class ArchiveWorker:
    def __init__(
        self,
        config: VidetteConfig,
        *,
        emit: EmitCallback | None = None,
        tell: TellCallback | None = None,
        clock: Callable[[], float] = time.time,
        measure: Callable[[], list[Pressure]] | None = None,
    ) -> None:
        self.config = config
        self._emit = emit
        self.tell = tell  # the bot sets it: the owner hears of a failing archive once a day
        self._clock = clock
        self._measure = measure  # tests: the folders' pressure without walking them
        self._stop = threading.Event()
        self._task: asyncio.Task[None] | None = None
        self.last: RunReport | None = None
        self._busy_said = False

    def start(self) -> None:
        if self._task is None and self.config.archive.enabled:
            self._task = asyncio.create_task(self._loop(), name="archive")

    async def stop(self) -> None:
        self._stop.set()  # a run in progress ends after the object it is sending
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception:  # the loop survives anything
                logger.exception("archive: scheduling failed")
            await asyncio.sleep(CHECK_EVERY_S)

    async def tick(self) -> RunReport | None:
        """One look: the night's run when it is due, else an early one when a folder
        needs it (ADR-0039)."""
        now = self._clock()
        state = read_state(self.config)
        if due(self.config, now, state):
            return await self.run_once()
        if not early_due(self.config, now, state):
            return None
        pressure = await asyncio.to_thread(self.pressure, now, state)
        if not pressure:
            return None
        return await self.run_once(pressure=pressure)

    def pressure(self, now: float, state: dict[str, Any]) -> list[Pressure]:
        """The folders that call an early run (blocking: walks them). Nothing while
        another run holds the lock: it may be making room right now."""
        if self._measure is not None:
            return self._measure()
        try:
            if Archiver(self.config, clock=self._clock).busy():
                return []
        except ArchiveError:
            pass  # a config problem: the run says it, once a day
        started = state.get("started")
        since = float(started) if isinstance(started, int | float) else 0.0
        return pressures(self.config, now, since=since)

    async def run_once(self, *, pressure: list[Pressure] | None = None) -> RunReport | None:
        try:
            archiver = Archiver(self.config, clock=self._clock, stop=self._stop)
        except ArchiveError as exc:
            await self._failed(str(exc))
            return None
        if pressure:
            logger.info("archive: early run starts (%s): %s", archiver.target.label,
                        "; ".join(p.line() for p in pressure))  # fmt: skip
        else:
            logger.info("archive: run starts (%s)", archiver.target.label)
        report = await asyncio.shield(asyncio.to_thread(archiver.run, pressure=pressure))
        if report.busy:  # said once while it lasts: the night's run looks every minute
            if not self._busy_said:
                logger.info("archive: another run is in progress; looking again every minute")
            self._busy_said = True
            return report
        self._busy_said = False
        self.last = report
        logger.info("archive: %s", report.line())
        if report.error is not None or (report.stopped and "failures" in report.stopped):
            await self._failed(report.error or report.stopped or "?")
        return report

    async def _failed(self, error: str) -> None:
        logger.warning("archive: %s", error)
        if self._emit is not None:
            with contextlib.suppress(Exception):
                await self._emit("archive.failed", {"error": error[:300]})
        await self._tell_once(error)

    async def _tell_once(self, error: str) -> None:
        """The owner hears of a failing archive once a local day (the day is kept next to
        the database, so a restart does not tell again)."""
        if self.tell is None:
            return
        today = datetime.fromtimestamp(self._clock()).strftime("%Y-%m-%d")
        if _told_day(self.config) == today:
            return
        try:
            await self.tell(error[:300])
        except Exception:  # Telegram did not take it: the next failure tries again
            logger.warning("archive: could not tell the owner", exc_info=True)
            return
        with contextlib.suppress(OSError):
            write_private(state_dir(self.config) / TOLD_FILE,
                          (json.dumps({"day": today}) + "\n").encode())  # fmt: skip
