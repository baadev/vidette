"""Asking the cameras' own detectors, all the time, and answering for a stretch of it.

One task per configured camera asks it every `poll_every` which of its classes are on
(vidette.cameraai.reolink) and keeps the last `keep` of answers. `evidence` turns the
answers from a little before a clip to a little after it into `intent.camera_ai`
(vidette.cameraai.evidence). A camera that stops answering is retried with a growing
pause (at most 30 s), logged once, then every 5 minutes, and becomes a system event;
it never holds up a verdict: its events simply get no camera evidence (`covered: false`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from vidette.cameraai.evidence import CLASSES, Sample, SampleRing, on_classes, summarize
from vidette.cameraai.reolink import CameraApiError, ReolinkApi, credentials_from_file
from vidette.core.config import CameraAiCamera, CameraAiConfig

logger = logging.getLogger(__name__)

Emit = Callable[[str, dict[str, Any]], Awaitable[None]]
MAX_PAUSE_S = 30.0
REPEAT_LOG_S = 300.0


class AiSource(Protocol):
    async def ai_state(self, channel: int = 0) -> dict[str, Any]: ...

    async def aclose(self) -> None: ...


def source_for(camera: CameraAiCamera) -> AiSource:
    credentials = credentials_from_file(
        camera.credentials_file,
        username_key=camera.username_key,
        password_key=camera.password_key,
    )
    return ReolinkApi(
        camera.host, credentials, port=camera.port, https=camera.https, verify=camera.verify_tls
    )


class CameraAiWatcher:
    def __init__(
        self,
        config: CameraAiConfig,
        *,
        emit: Emit | None = None,
        sources: Mapping[str, AiSource] | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._config = config
        self._emit = emit
        self._clock = clock
        self._sleep = sleep
        self._every_s = config.poll_every_s
        self._rings = {name: SampleRing(config.keep_s) for name in config.cameras}
        self._sources: dict[str, AiSource] = dict(sources or {})
        self._tasks: list[asyncio.Task[None]] = []
        self.errors: dict[str, str] = {}  # camera → its last error, while it does not answer

    @property
    def cameras(self) -> list[str]:
        return list(self._config.cameras)

    def uses(self, camera: str) -> bool:
        """Whether this camera's detector may change what is judged (`onboard_ai`)."""
        found = self._config.cameras.get(camera)
        return found is not None and found.onboard_ai

    @property
    def animal_max_person(self) -> float:
        return self._config.animal_max_person

    def start(self) -> None:
        for name, camera in self._config.cameras.items():
            task = asyncio.create_task(self._poll(name, camera), name=f"camera-ai {name}")
            self._tasks.append(task)

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        for source in self._sources.values():
            with contextlib.suppress(Exception):
                await source.aclose()

    async def poll_once(self, name: str) -> Sample:
        """Ask one camera once and keep its answer (the loop's step; also for tests)."""
        camera = self._config.cameras[name]
        source = self._sources.get(name)
        if source is None:
            source = self._sources[name] = source_for(camera)
        sent = self._clock()
        state = await source.ai_state(camera.channel)
        sample = Sample(at=(sent + self._clock()) / 2, on=on_classes(state, CLASSES))
        self._rings[name].add(sample)
        return sample

    async def _poll(self, name: str, camera: CameraAiCamera) -> None:
        failures = 0
        logged_at = 0.0
        while True:
            started = self._clock()
            try:
                await self.poll_once(name)
            except (CameraApiError, OSError) as exc:
                failures += 1
                self.errors[name] = str(exc)
                if failures == 1 or self._clock() - logged_at >= REPEAT_LOG_S:
                    logged_at = self._clock()
                    logger.warning("camera AI of %s does not answer: %s", name, exc)
                    if self._emit is not None:
                        with contextlib.suppress(Exception):
                            await self._emit(
                                "camera_ai.unavailable", {"camera": name, "error": str(exc)}
                            )
                await self._sleep(min(MAX_PAUSE_S, self._every_s * 2 ** min(failures, 6)))
                continue
            if failures:
                logger.info("camera AI of %s answers again after %d failure(s)", name, failures)
                failures = 0
                self.errors.pop(name, None)
            await self._sleep(max(0.0, self._every_s - (self._clock() - started)))

    async def evidence(
        self, camera: str, started_at: float, ended_at: float | None
    ) -> dict[str, Any] | None:
        """`intent.camera_ai` for a clip of `camera`; None for a camera not watched."""
        ring = self._rings.get(camera)
        if ring is None:
            return None
        pad = self._config.pad_s
        start = started_at - pad
        end = min((ended_at or started_at) + pad, self._clock())
        source = self._config.cameras[camera].kind
        return summarize(
            ring.between(start, end), start, max(end, start), every_s=self._every_s, source=source
        )
