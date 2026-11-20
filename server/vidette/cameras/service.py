"""Cameras added from the web app, tied to the running server.

`CameraService` owns the list (the `managed_cameras` table), each camera's private
address file, its recorder (through `CameraSupervisor`) and its clip folder, which it
hands to the clip-folder source so the camera's clips become incidents like any other.
It also assembles the health view for every camera the server knows, managed or not.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from vidette.cameras import discovery
from vidette.cameras.health import (
    STARTING_FOR_S,
    CameraHealth,
    DiskOut,
    HealthProbe,
    Problem,
    disk_of,
    folder_problems,
    judge_facts,
)
from vidette.cameras.models import (
    ManagedCamera,
    dataset_dir,
    free_id,
    log_file,
    url_file,
)
from vidette.cameras.supervisor import CameraSupervisor, reap_orphan, tail
from vidette.collect.collector import LOCK_FILE, STATE_DIR, tcp_reachable
from vidette.collect.target import ENV_VAR as RTSP_ENV_VAR
from vidette.core.config import ClipFolderConfig, VidetteConfig
from vidette.db import Database
from vidette.paths import git_work_tree, private_dir, write_private
from vidette.units import parse_duration, parse_size

logger = logging.getLogger(__name__)

EmitCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
JUDGED_ROWS = 30


class CameraError(Exception):
    """A camera cannot be added or changed; `code` is for the web app's copy."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


def recorder_command(
    camera: ManagedCamera, config: VidetteConfig, root: Path, config_path: Path | None
) -> list[str]:
    """`vidette collect` for one camera, with the limits from `managed_cameras:`."""
    managed = config.managed_cameras
    command = [
        sys.executable, "-m", "vidette", "collect", str(dataset_dir(root, camera.id)),
        "--camera", camera.id,
        "--url-file", str(url_file(root, camera.id)),
        "--max-size", managed.max_size,
        "--min-free", managed.min_free,
        "--rotate", str(camera.rotate),
    ]  # fmt: skip
    if parse_duration(managed.early) > 0:
        command += ["--early", managed.early]
    if camera.mode == "continuous":
        command += ["--continuous", "--ring-size", managed.ring_size]
        if managed.ring_dir is not None:
            command += ["--ring-dir", str(managed.ring_dir.expanduser())]
    if config_path is not None and config_path.is_file():
        # the oldest clips nothing needs make room; the server's own database says which
        command += ["--prune-oldest", "--serve-config", str(config_path)]
    return command


def log_problem(lines: list[str]) -> str | None:
    """What the recorder's last lines say is wrong, as a problem code, if anything."""
    for line in reversed(lines):
        text = line.lower()
        if "rejected the username or password" in text:
            return "recorder_auth"
        if "another collector" in text:
            return "recorder_locked"
        if "not recording:" in text:
            return "recorder_disk"
        if "not found on path" in text:
            return "no_ffmpeg"
        if "session" in text or "clip" in text or "recording" in text:
            return None  # it has worked since
    return None


class CameraService:
    def __init__(
        self,
        config: VidetteConfig,
        db: Database,
        *,
        emit: EmitCallback,
        config_path: Path | None = None,
        add_folder: Callable[[ClipFolderConfig], None],
        remove_folder: Callable[[Path], Awaitable[None]],
        reach: Callable[[str, int], Awaitable[bool]] = tcp_reachable,
        supervisor: CameraSupervisor | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.db = db
        self._emit = emit
        self._config_path = config_path
        self._add_folder = add_folder
        self._remove_folder = remove_folder
        self._clock = clock
        self.root = (
            config.managed_cameras.dir or config.storage.media_dir / "cameras"
        ).expanduser()
        self.supervisor = supervisor or CameraSupervisor(emit=emit, clock=clock)
        self.probe = HealthProbe(reach=reach, clock=clock)
        self._cameras: dict[str, ManagedCamera] = {}
        self._lock = asyncio.Lock()
        self._recording = False

    # --- the list ---------------------------------------------------------------------------

    def cameras(self) -> list[ManagedCamera]:
        return list(self._cameras.values())

    def get(self, camera_id: str) -> ManagedCamera | None:
        return self._cameras.get(camera_id)

    def excluded(self) -> discovery.Excluded:
        return discovery.Excluded.load(self.config.managed_cameras.discovery.exclude)

    def folder_of(self, camera: ManagedCamera) -> ClipFolderConfig:
        return ClipFolderConfig(path=dataset_dir(self.root, camera.id), camera=camera.id)

    async def load(self) -> None:
        """Read the list and hand every enabled camera's folder to the incident source."""
        for camera_id, raw in await self.db.list_managed_cameras():
            try:
                camera = ManagedCamera.model_validate(raw)
            except ValueError as exc:
                logger.error("managed camera %s is unreadable and skipped: %s", camera_id, exc)
                continue
            self._cameras[camera.id] = camera
            if camera.enabled:
                self._attach(camera)

    async def start(self) -> None:
        """Start a recorder for every enabled camera (after `load`)."""
        self._recording = True
        for camera in self._cameras.values():
            if camera.enabled:
                self._record(camera)

    async def stop(self) -> None:
        self._recording = False
        await self.supervisor.stop_all()

    def _attach(self, camera: ManagedCamera) -> None:
        self._add_folder(self.folder_of(camera))
        telegram = self.config.notifications.telegram
        if telegram is not None:
            telegram.camera_names.setdefault(camera.id, camera.name)

    def _record(self, camera: ManagedCamera) -> None:
        if not self._recording:
            return
        dataset = dataset_dir(self.root, camera.id)
        reap_orphan(dataset / STATE_DIR / LOCK_FILE, str(dataset))
        env = {k: v for k, v in os.environ.items() if k != RTSP_ENV_VAR}
        self.supervisor.start(
            camera.id,
            recorder_command(camera, self.config, self.root, self._config_path),
            log_file(self.root, camera.id),
            env,
        )

    def check_root(self) -> None:
        repo = git_work_tree(self.root)
        if repo is not None:
            raise CameraError(
                "bad_folder",
                f"the cameras folder {self.root} is inside the git repository {repo}; real "
                "footage must never be committed. Set managed_cameras.dir to a folder "
                "outside any repository",
            )

    async def create(
        self,
        *,
        name: str,
        url: str,
        host: str,
        port: int,
        vendor: str | None,
        mode: str = "continuous",
        rotate: int = 0,
    ) -> ManagedCamera:
        self.check_root()
        async with self._lock:
            taken = {*self._cameras, *(f.camera for f in self.config.clip_folders)}
            now = self._clock()
            camera = ManagedCamera.model_validate(
                {
                    "id": free_id(name, taken),
                    "name": name.strip(),
                    "host": host,
                    "port": port,
                    "vendor": vendor,
                    "mode": mode,
                    "rotate": rotate,
                    "created_at": now,
                    "updated_at": now,
                }
            )
            private_dir(self.root)
            write_private(url_file(self.root, camera.id), (url.strip() + "\n").encode())
            dataset_dir(self.root, camera.id).mkdir(parents=True, exist_ok=True)
            await self.db.put_managed_camera(camera.id, camera.model_dump())
            self._cameras[camera.id] = camera
            self._attach(camera)
            self._record(camera)
        await self._emit("camera.added", {"camera": camera.id, "name": camera.name})
        return camera

    async def update(
        self,
        camera_id: str,
        *,
        name: str | None = None,
        enabled: bool | None = None,
        rotate: int | None = None,
    ) -> ManagedCamera:
        async with self._lock:
            before = self._cameras.get(camera_id)
            if before is None:
                raise CameraError("not_found", f"no camera '{camera_id}'")
            changes: dict[str, Any] = {"updated_at": self._clock()}
            if name is not None:
                changes["name"] = name.strip()
            if enabled is not None:
                changes["enabled"] = enabled
            if rotate is not None:
                changes["rotate"] = rotate
            camera = ManagedCamera.model_validate({**before.model_dump(), **changes})
            await self.db.put_managed_camera(camera.id, camera.model_dump())
            self._cameras[camera.id] = camera
            telegram = self.config.notifications.telegram
            if telegram is not None and telegram.camera_names.get(camera.id) == before.name:
                telegram.camera_names[camera.id] = camera.name
            restart = camera.rotate != before.rotate or camera.enabled != before.enabled
            if restart:
                await self.supervisor.stop(camera.id)
                if camera.enabled:
                    self._attach(camera)
                    self._record(camera)
        return camera

    async def delete(self, camera_id: str) -> bool:
        """Stop recording and forget the camera and its address. Its clips stay on disk:
        events and labels point at them."""
        async with self._lock:
            camera = self._cameras.pop(camera_id, None)
            if camera is None:
                return False
            await self.supervisor.stop(camera_id)
            await self._remove_folder(dataset_dir(self.root, camera_id))
            url_file(self.root, camera_id).unlink(missing_ok=True)
            await self.db.delete_managed_camera(camera_id)
            self.probe.forget(dataset_dir(self.root, camera_id))
        await self._emit("camera.removed", {"camera": camera_id})
        return True

    # --- discovery --------------------------------------------------------------------------

    async def discover(self) -> list[discovery.Found]:
        known = {camera.host for camera in self._cameras.values()}
        return await discovery.discover(excluded=self.excluded(), skip=known)

    # --- health -----------------------------------------------------------------------------

    def disk(self) -> DiskOut | None:
        return disk_of(self.root, parse_size(self.config.managed_cameras.min_free))

    async def snapshot_path(self, camera_id: str) -> Path | None:
        root = self._folder_path(camera_id)
        return None if root is None else (await self.probe.folder(root)).frame

    def _folder_path(self, camera_id: str) -> Path | None:
        if camera_id in self._cameras:
            return dataset_dir(self.root, camera_id)
        for folder in self.config.clip_folders:
            if folder.camera == camera_id:
                return folder.path
        return None

    def _display_name(self, camera_id: str) -> str:
        telegram = self.config.notifications.telegram
        if telegram is not None and camera_id in telegram.camera_names:
            return telegram.camera_names[camera_id]
        return camera_id

    async def health(self, *, judge_on: bool) -> list[CameraHealth]:
        now = self._clock()
        cap = parse_size(self.config.managed_cameras.max_size)
        reports: list[CameraHealth] = []
        managed_paths = {str(dataset_dir(self.root, c)) for c in self._cameras}
        for camera in self._cameras.values():
            reports.append(await self._managed_health(camera, now=now, cap=cap, judge=judge_on))
        for folder in self.config.clip_folders:
            if str(folder.path) in managed_paths:
                continue
            report = CameraHealth(
                id=folder.camera,
                name=self._display_name(folder.camera),
                managed=False,
                source="folder",
            )
            facts = await self.probe.folder(folder.path)
            self._fill(report, facts)
            if not facts.exists:
                report.state = "offline"
            elif facts.last_clip_at is None:
                report.state = "unknown"
            else:
                report.state = "online" if now - facts.last_clip_at <= 86400 else "quiet"
            await self._judge(report, now=now)
            report.problems = folder_problems(report, facts, now=now, judge_on=judge_on)
            reports.append(report)
        frigate = self.config.frigate
        if frigate is not None and isinstance(frigate.cameras, list):
            for name in frigate.cameras:
                report = CameraHealth(
                    id=name, name=self._display_name(name), managed=False, source="frigate"
                )
                await self._judge(report, now=now)
                reports.append(report)
        return reports

    def _fill(self, report: CameraHealth, facts: Any) -> None:
        report.last_clip_at = facts.last_clip_at
        report.clips_24h = facts.clips_24h if facts.exists else None
        report.width, report.height = facts.width, facts.height
        if facts.rotation in (90, 270) and facts.width and facts.height:
            report.width, report.height = facts.height, facts.width
        report.fps, report.codec = facts.fps, facts.codec
        report.disk_bytes = facts.disk_bytes if facts.exists else None
        if facts.frame is not None:
            stamp = int(facts.frame.stat().st_mtime) if facts.frame.is_file() else 0
            report.snapshot = f"/api/v1/cameras/{report.id}/snapshot?v={stamp}"

    async def _judge(self, report: CameraHealth, *, now: float) -> None:
        rows = await self.db.list_events(camera=report.id, limit=JUDGED_ROWS)
        report.judge_latency_s, report.judged, report.alerts_24h = judge_facts(rows, now=now)
        if report.last_clip_at is None and rows and report.source == "frigate":
            report.last_clip_at = rows[0].started_at
            report.state = "online" if now - rows[0].started_at <= 86400 else "quiet"

    async def _managed_health(
        self, camera: ManagedCamera, *, now: float, cap: int, judge: bool
    ) -> CameraHealth:
        report = CameraHealth(
            id=camera.id,
            name=camera.name,
            managed=True,
            source="app",
            enabled=camera.enabled,
            host=camera.host,
            vendor=camera.vendor,
            mode=camera.mode,
            rotate=camera.rotate,
            disk_cap_bytes=cap,
        )
        facts = await self.probe.folder(dataset_dir(self.root, camera.id))
        self._fill(report, facts)
        await self._judge(report, now=now)
        recorder = self.supervisor.status(camera.id)
        report.recorder_restarts = recorder.restarts
        report.recorder_since = recorder.started_at
        problems: list[Problem] = []
        if not camera.enabled:
            report.state = "paused"
        elif recorder.failing or (not recorder.running and recorder.failures > 0):
            report.state = "offline"
            code = log_problem([recorder.last_line or ""]) or "recorder_failing"
            problems.append(Problem(code=code, severity="error"))
        elif not recorder.running:
            report.state = "starting" if self._recording else "unknown"
        else:
            said = log_problem(tail(log_file(self.root, camera.id)))
            reachable = await self.probe.reachable(camera.host, camera.port)
            if said is not None:
                report.state = "offline" if said != "recorder_disk" else "online"
                problems.append(Problem(code=said, severity="error"))
            elif not reachable:
                if camera.mode == "wake":
                    report.state = "asleep"
                else:
                    report.state = "offline"
                    problems.append(
                        Problem(
                            code="unreachable",
                            severity="error",
                            params={"host": camera.host, "port": camera.port},
                        )
                    )
            elif (
                recorder.started_at is not None
                and now - recorder.started_at < STARTING_FOR_S
                and facts.last_clip_at is None
            ):
                report.state = "starting"
            else:
                report.state = "online"
        report.problems = problems + folder_problems(report, facts, now=now, judge_on=judge)
        return report
