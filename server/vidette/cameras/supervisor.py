"""One recorder per camera, kept running by the server itself.

A recorder is `vidette collect` as a child process: the same code a launchd or systemd
unit would run, with the same limits, so nothing about recording changes. What changes
is who looks after it: the server starts it, restarts it when it dies (with a growing
pause, so a camera with a wrong password is not hammered), stops it cleanly on shutdown
and can say at any moment whether it runs.

A child's output goes to `<cameras dir>/logs/<id>.log` (the collector scrubs the
camera's login out of every line it writes). The log is cut back when it passes a few
megabytes; the last line is what the health view shows when a recorder keeps dying.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

EmitCallback = Callable[[str, dict[str, Any]], Awaitable[None]]

BACKOFF_FIRST_S = 2.0
BACKOFF_MAX_S = 60.0
HEALTHY_AFTER_S = 60.0  # a run this long resets the pause and the failure count
STOP_GRACE_S = 20.0  # a clean stop finishes the clip in progress
LOG_MAX_BYTES = 4_000_000
LOG_KEEP_BYTES = 1_000_000
FAILING_AFTER = 3  # this many quick deaths in a row is "it does not start", not a hiccup


@dataclass
class RecorderStatus:
    running: bool = False
    pid: int | None = None
    started_at: float | None = None  # this run
    restarts: int = 0  # since the server started
    failures: int = 0  # quick deaths in a row
    last_exit: int | None = None
    last_exit_at: float | None = None
    last_line: str | None = None  # the log's last line at the last death

    @property
    def failing(self) -> bool:
        return self.failures >= FAILING_AFTER


def trim_log(path: Path) -> None:
    """Keep the tail of a log that grew past `LOG_MAX_BYTES`."""
    try:
        if path.stat().st_size <= LOG_MAX_BYTES:
            return
        with path.open("rb") as handle:
            handle.seek(-LOG_KEEP_BYTES, os.SEEK_END)
            tail = handle.read()
        path.write_bytes(tail.split(b"\n", 1)[-1])
    except OSError:
        pass


def tail(path: Path, lines: int = 8) -> list[str]:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 6000))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return [line[:300] for line in text.strip().splitlines()[-lines:]]


def last_line(path: Path) -> str | None:
    lines = tail(path, 1)
    return lines[-1] if lines else None


def reap_orphan(lock: Path, marker: str) -> int | None:
    """Stop a recorder a killed server left behind (it would hold the camera and the
    folder's lock forever). `lock` is the collector's lock file ("pid N"); the process is
    only signalled when its command line is a `vidette collect` of this very folder
    (`marker`). Returns the pid it asked to stop."""
    try:
        pid = int(lock.read_text(encoding="utf-8").split()[-1])
    except (OSError, ValueError, IndexError):
        return None
    if pid == os.getpid():
        return None
    try:
        import subprocess

        shown = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5, check=False,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    if "collect" not in shown or marker not in shown:
        return None
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGTERM)
        return pid
    return None


class CameraSupervisor:
    def __init__(
        self,
        *,
        emit: EmitCallback,
        clock: Callable[[], float] = time.time,
        backoff_first_s: float = BACKOFF_FIRST_S,
        healthy_after_s: float = HEALTHY_AFTER_S,
    ) -> None:
        self._emit = emit
        self._clock = clock
        self._backoff_first_s = backoff_first_s
        self._healthy_after_s = healthy_after_s
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._status: dict[str, RecorderStatus] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    def status(self, camera_id: str) -> RecorderStatus:
        return self._status.get(camera_id, RecorderStatus())

    def running(self) -> list[str]:
        return [camera_id for camera_id, task in self._tasks.items() if not task.done()]

    def start(
        self, camera_id: str, command: list[str], log: Path, env: dict[str, str] | None = None
    ) -> None:
        """Keep `command` running for this camera until `stop`. A second start is a no-op."""
        task = self._tasks.get(camera_id)
        if task is not None and not task.done():
            return
        self._status[camera_id] = RecorderStatus()
        self._tasks[camera_id] = asyncio.create_task(
            self._keep(camera_id, command, log, env), name=f"recorder:{camera_id}"
        )

    async def stop(self, camera_id: str) -> None:
        task = self._tasks.pop(camera_id, None)
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        status = self._status.get(camera_id)
        if status is not None:
            status.running, status.pid = False, None

    async def stop_all(self) -> None:
        await asyncio.gather(*(self.stop(camera_id) for camera_id in list(self._tasks)))

    async def _keep(
        self, camera_id: str, command: list[str], log: Path, env: dict[str, str] | None
    ) -> None:
        status = self._status[camera_id]
        pause = self._backoff_first_s
        while True:
            log.parent.mkdir(parents=True, exist_ok=True)
            trim_log(log)
            began = self._clock()
            try:
                with log.open("ab") as sink:
                    proc = await asyncio.create_subprocess_exec(
                        *command,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=sink,
                        stderr=sink,
                        env=env,
                    )
            except OSError as exc:
                status.last_line = f"cannot start the recorder: {exc}"
                status.failures += 1
                code: int | None = None
            else:
                self._procs[camera_id] = proc
                status.running, status.pid, status.started_at = True, proc.pid, began
                try:
                    code = await proc.wait()
                except asyncio.CancelledError:
                    await self._terminate(proc)
                    raise
                finally:
                    self._procs.pop(camera_id, None)
                    status.running, status.pid = False, None
                status.last_line = last_line(log)
            lasted = self._clock() - began
            status.last_exit, status.last_exit_at = code, self._clock()
            if lasted >= self._healthy_after_s:
                pause, status.failures = self._backoff_first_s, 0
            status.failures += 1
            status.restarts += 1
            # the first death and the moment it becomes "does not start" are worth an event
            if status.failures in (1, FAILING_AFTER):
                await self._emit(
                    "camera.recorder_stopped",
                    {
                        "camera": camera_id,
                        "exit": code,
                        "ran_s": round(lasted, 1),
                        "failures": status.failures,
                        "last_line": status.last_line,
                    },
                )
            logger.warning(
                "recorder %s stopped (exit %s after %.0f s); next try in %.0f s",
                camera_id, code, lasted, pause,
            )  # fmt: skip
            await asyncio.sleep(pause)
            pause = min(pause * 2, BACKOFF_MAX_S)

    @staticmethod
    async def _terminate(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), STOP_GRACE_S)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
