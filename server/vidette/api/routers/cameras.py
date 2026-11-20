"""Cameras in the web app: find, test, add, look after (docs/cameras-in-the-app.md).

- `GET  /api/v1/cameras`: every camera the server knows with its health (read:streams).
- `POST /api/v1/cameras/discover`: look for cameras on the home network (write:config).
- `POST /api/v1/cameras/test`: try a login on one camera; facts and a snapshot, or why not.
- `POST /api/v1/cameras`: save a tested camera; its recorder starts at once.
- `PATCH /api/v1/cameras/{id}`: rename, pause or resume, turn the picture.
- `DELETE /api/v1/cameras/{id}`: stop recording and forget it (clips stay).
- `GET  /api/v1/cameras/{id}/snapshot`: its newest key frame.

A camera's login and password come in with `test` and `POST` and go to one private file;
no answer of this API ever carries them back. Failures are codes (`code`) the web app
has words for, plus a `detail` sentence for API users.
"""

from __future__ import annotations

import base64
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from vidette.api.errors import problem
from vidette.auth.deps import require_scope
from vidette.auth.service import Principal
from vidette.cameras import probe
from vidette.cameras.discovery import resolve_excluded
from vidette.cameras.health import CameraHealth, DiskOut
from vidette.cameras.models import VENDORS, candidate_paths, rtsp_url, split_url
from vidette.cameras.service import CameraError
from vidette.core.config import VlmBackend
from vidette.runtime import AppRuntime

router = APIRouter(prefix="/api/v1/cameras", tags=["cameras"])

_READ = require_scope("read:streams")
_WRITE = require_scope("write:config")

MAX_PATHS_TRIED = 4


class VendorOut(BaseModel):
    id: str
    label: str


class CamerasOut(BaseModel):
    cameras: list[CameraHealth]
    disk: DiskOut | None
    judge_on: bool
    can_add: bool
    cannot_add_reason: str | None = None
    discovery: bool
    vendors: list[VendorOut]


class FoundOut(BaseModel):
    host: str
    port: int | None
    rtsp: bool
    onvif: bool
    vendor: str | None
    maker: str | None
    name: str | None


class DiscoverOut(BaseModel):
    found: list[FoundOut]
    scanned: bool


class StreamIn(BaseModel):
    """Where the camera is and how to log in. Either `url` (a full rtsp:// address a
    person pasted) or `host` with a login; `path` only when they know it."""

    url: str | None = Field(default=None, max_length=500)
    host: str | None = Field(default=None, max_length=253)
    port: int = Field(default=554, ge=1, le=65535)
    username: str = Field(default="", max_length=100)
    password: str = Field(default="", max_length=200)
    vendor: str | None = None
    path: str | None = Field(default=None, max_length=300)
    rotate: Literal[0, 90, 180, 270] = 0


class TestOut(BaseModel):
    ok: bool
    code: str | None = None
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    path: str | None = None
    snapshot: str | None = None  # data:image/jpeg;base64,…


class CameraIn(StreamIn):
    name: str = Field(min_length=1, max_length=60)
    path: str | None = Field(default=None, max_length=300)  # the one `test` found
    mode: Literal["continuous", "wake"] = "continuous"


class CameraPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    enabled: bool | None = None
    rotate: Literal[0, 90, 180, 270] | None = None


def _runtime(request: Request) -> AppRuntime:
    return cast(AppRuntime, request.app.state.runtime)


def _target(body: StreamIn) -> tuple[str, int, list[str]]:
    """(host, port, full URLs to try, the likeliest first)."""
    if body.url:
        try:
            host, port, _path = split_url(body.url)
        except ValueError as exc:
            raise problem(
                422, "Not a camera address", f"{exc}, e.g. rtsp://192.0.2.10/stream1"
            ) from None
        return host, port, [body.url.strip()]
    if not body.host or not body.host.strip():
        raise problem(422, "No address", "give the camera's address (host) or a full rtsp:// URL")
    host = body.host.strip()
    paths = candidate_paths(body.vendor, body.path)[:MAX_PATHS_TRIED]
    return host, body.port, [
        rtsp_url(host, body.port, path, body.username, body.password) for path in paths
    ]


def _refuse_excluded(rt: AppRuntime, host: str) -> None:
    if resolve_excluded(host, rt.cameras.excluded()):
        raise problem(
            409,
            "Address on the never-touch list",
            f"{host} is listed in managed_cameras.discovery.exclude (or the "
            "discovery-exclude file); Vidette does not connect to it",
        )


async def _test(body: StreamIn) -> tuple[probe.StreamTest, str | None]:
    """Try each candidate until one shows a picture; (result, the URL that worked)."""
    _host, _port, urls = _target(body)
    last = probe.StreamTest(ok=False, code=probe.FAILED)
    for url in urls:
        result = await probe.test_stream(url, rotation=body.rotate)
        if result.ok:
            return result, url
        last = result
        # only a wrong stream address is worth another try: a refused login or a closed
        # port will not get better, and every try is a login attempt on the camera
        if result.code != probe.NOT_FOUND:
            break
    return last, None


@router.get("")
async def list_cameras(
    request: Request, principal: Annotated[Principal, Depends(_READ)]
) -> CamerasOut:
    rt = _runtime(request)
    judge_on = await rt.vlm_backend() is not VlmBackend.none
    reason: str | None = None
    try:
        rt.cameras.check_root()
    except CameraError as exc:
        reason = str(exc)
    return CamerasOut(
        cameras=await rt.cameras.health(judge_on=judge_on),
        disk=rt.cameras.disk(),
        judge_on=judge_on,
        can_add=reason is None,
        cannot_add_reason=reason,
        discovery=rt.config.managed_cameras.discovery.enabled,
        vendors=[VendorOut(id=v.id, label=v.label) for v in VENDORS],
    )


@router.post("/discover")
async def discover(
    request: Request, principal: Annotated[Principal, Depends(_WRITE)]
) -> DiscoverOut:
    rt = _runtime(request)
    if not rt.config.managed_cameras.discovery.enabled:
        return DiscoverOut(found=[], scanned=False)
    found = await rt.cameras.discover()
    return DiscoverOut(
        scanned=True,
        found=[
            FoundOut(
                host=f.host,
                port=f.rtsp_port,
                rtsp=f.rtsp,
                onvif=f.onvif,
                vendor=f.vendor,
                maker=f.maker,
                name=f.name,
            )
            for f in found
        ],
    )


@router.post("/test")
async def test_camera(
    body: StreamIn, request: Request, principal: Annotated[Principal, Depends(_WRITE)]
) -> TestOut:
    rt = _runtime(request)
    host, _port, _urls = _target(body)
    _refuse_excluded(rt, host)
    result, url = await _test(body)
    snapshot = None
    if result.snapshot is not None:
        snapshot = "data:image/jpeg;base64," + base64.b64encode(result.snapshot).decode()
    path = None
    if url is not None and not body.url:
        path = split_url(url)[2]
    return TestOut(
        ok=result.ok,
        code=result.code,
        codec=result.codec,
        width=result.width,
        height=result.height,
        fps=result.fps,
        path=path,
        snapshot=snapshot,
    )


@router.post("", status_code=201)
async def add_camera(
    body: CameraIn, request: Request, principal: Annotated[Principal, Depends(_WRITE)]
) -> CameraHealth:
    rt = _runtime(request)
    host, port, urls = _target(body)
    _refuse_excluded(rt, host)
    if any(camera.host == host and camera.port == port for camera in rt.cameras.cameras()):
        raise problem(
            409, "Camera already added", f"a camera at {host} is already in the list"
        )
    try:
        camera = await rt.cameras.create(
            name=body.name,
            url=urls[0],
            host=host,
            port=port,
            vendor=body.vendor,
            mode=body.mode,
            rotate=body.rotate,
        )
    except CameraError as exc:
        raise problem(409, "Camera not added", str(exc)) from None
    except ValueError as exc:
        raise problem(422, "Camera not added", str(exc)) from None
    return await _one(rt, camera.id)


async def _one(rt: AppRuntime, camera_id: str) -> CameraHealth:
    judge_on = await rt.vlm_backend() is not VlmBackend.none
    for report in await rt.cameras.health(judge_on=judge_on):
        if report.id == camera_id and report.managed:
            return report
    raise problem(404, "Camera not found", "list cameras via GET /api/v1/cameras")


@router.patch("/{camera_id}")
async def change_camera(
    camera_id: str,
    body: CameraPatch,
    request: Request,
    principal: Annotated[Principal, Depends(_WRITE)],
) -> CameraHealth:
    rt = _runtime(request)
    try:
        await rt.cameras.update(
            camera_id, name=body.name, enabled=body.enabled, rotate=body.rotate
        )
    except CameraError:
        raise problem(
            404,
            "Camera not found",
            "only cameras added from the web app can be changed here; cameras from the "
            "config file are changed there",
        ) from None
    return await _one(rt, camera_id)


@router.delete("/{camera_id}", status_code=204)
async def remove_camera(
    camera_id: str, request: Request, principal: Annotated[Principal, Depends(_WRITE)]
) -> None:
    if not await _runtime(request).cameras.delete(camera_id):
        raise problem(
            404,
            "Camera not found",
            "only cameras added from the web app can be removed here; cameras from the "
            "config file are removed there",
        )


@router.get("/{camera_id}/snapshot")
async def snapshot(
    camera_id: str, request: Request, principal: Annotated[Principal, Depends(_READ)]
) -> FileResponse:
    path = await _runtime(request).cameras.snapshot_path(camera_id)
    if path is None or not path.is_file():
        raise problem(404, "No picture yet", "the camera has not recorded a clip yet")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private"})
