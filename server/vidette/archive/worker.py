"""The archive inside `vidette serve` (ADR-0035): once a night in `archive.window`, every
`vacation_every` on vacation; the run itself (files, age, ssh) in a thread.

A run that ended on an error or on failures in a row is tried again 15 minutes later
while the window lasts; a run stopped by the window or by the target's `min_free` waits
for the next night. Whatever happens here never touches the live path: every failure is
logged and becomes one system event per run.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from vidette.archive.engine import Archiver, RunReport, read_state
from vidette.archive.target import ArchiveError
from vidette.core.config import VidetteConfig, in_window, window_minutes
from vidette.units import parse_duration
from vidette.vacation import read_vacation, vacation_path

logger = logging.getLogger(__name__)

EmitCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
CHECK_EVERY_S = 60.0
RETRY_AFTER_S = 900.0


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


class ArchiveWorker:
    def __init__(
        self,
        config: VidetteConfig,
        *,
        emit: EmitCallback | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._emit = emit
        self._clock = clock
        self._stop = threading.Event()
        self._task: asyncio.Task[None] | None = None
        self.last: RunReport | None = None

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
                if due(self.config, self._clock(), read_state(self.config)):
                    await self.run_once()
            except Exception:  # the loop survives anything
                logger.exception("archive: scheduling failed")
            await asyncio.sleep(CHECK_EVERY_S)

    async def run_once(self) -> RunReport | None:
        try:
            archiver = Archiver(self.config, clock=self._clock, stop=self._stop)
        except ArchiveError as exc:
            await self._failed(str(exc))
            return None
        logger.info("archive: run starts (%s)", archiver.target.label)
        report = await asyncio.shield(asyncio.to_thread(archiver.run))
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
