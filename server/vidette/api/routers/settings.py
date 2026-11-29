"""Settings the person changes from the web app: which VLM backend judges incidents, and
which model answers the questions in the chat.

`GET /api/v1/settings/vlm` (read:config) lists the three choices (off, local, cloud) with
the model, the endpoint, where frames go and today's usage against the budget.
`PUT /api/v1/settings/vlm` (write:config) stores the choice in the database; it wins over
`understanding.vlm.backend` in the config until changed again. Choosing a backend that
is not configured (cloud without a `cloud:` section) is refused with what to add. Each
change is recorded as a `vlm.backend_changed` system event.

`GET /api/v1/settings/assistant` and `PUT` do the same for who answers questions in the
Telegram bot (ADR-0044; the bot's /chat stores the same choice): `local` or `cloud`,
recorded as `assistant.backend_changed`. Refused while questions are off in the config
(`assistant.backend: none` or `enabled: false`).
"""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from vidette.api.errors import problem
from vidette.assistant import choice as chat_choice
from vidette.auth.deps import require_scope
from vidette.auth.service import Principal
from vidette.core.config import VlmBackend
from vidette.runtime import AppRuntime
from vidette.vlm.endpoint import (
    BACKEND_META_KEY,
    available_backends,
    endpoint_for,
    parse_choice,
)

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])

_REQUIRE_READ_CONFIG = require_scope("read:config")
_REQUIRE_WRITE_CONFIG = require_scope("write:config")

_LABELS = {VlmBackend.none: "Off", VlmBackend.local: "Local", VlmBackend.cloud: "Cloud"}


class UsageOut(BaseModel):
    calls: int
    limit: int
    usd: float


class VlmOptionOut(BaseModel):
    id: VlmBackend
    label: str
    available: bool
    reason: str | None = None  # why it cannot be chosen
    model: str | None = None
    endpoint: str | None = None
    privacy: str
    cloud: bool = False
    usage_today: UsageOut | None = None


class WorkerOut(BaseModel):
    running: bool
    policies: int
    judged: int
    confirmed: int
    dismissed: int
    undecided: int
    note: str


class VlmSettingsOut(BaseModel):
    backend: VlmBackend
    source: Literal["ui", "config"]
    config_backend: VlmBackend
    frames_per_call: int
    options: list[VlmOptionOut]
    worker: WorkerOut


class VlmSettingsIn(BaseModel):
    backend: VlmBackend


class AssistantOptionOut(BaseModel):
    id: chat_choice.Choice
    label: str
    available: bool
    reason: str | None = None  # why it cannot be chosen
    model: str | None = None
    privacy: str


class AssistantSettingsOut(BaseModel):
    backend: chat_choice.Backend
    source: Literal["ui", "config"]
    config_backend: chat_choice.Backend
    options: list[AssistantOptionOut]


class AssistantSettingsIn(BaseModel):
    backend: chat_choice.Choice


def _runtime(request: Request) -> AppRuntime:
    return cast(AppRuntime, request.app.state.runtime)


async def _settings(rt: AppRuntime) -> VlmSettingsOut:
    config = rt.config
    stored = parse_choice(await rt.db.get_meta(BACKEND_META_KEY))
    backend = await rt.vlm_backend()
    options: list[VlmOptionOut] = []
    for choice, reason in available_backends(config).items():
        if choice is VlmBackend.none:
            options.append(
                VlmOptionOut(
                    id=choice,
                    label=_LABELS[choice],
                    available=True,
                    privacy="No frames go anywhere. Incidents stay observed and nothing "
                    "notifies.",
                )
            )
            continue
        if reason is not None:
            options.append(
                VlmOptionOut(
                    id=choice,
                    label=_LABELS[choice],
                    available=False,
                    reason=reason,
                    privacy="When configured: frames from your cameras are sent to the "
                    "cloud provider you choose.",
                    cloud=choice is VlmBackend.cloud,
                )
            )
            continue
        endpoint = endpoint_for(config, choice)
        usage = await rt.vlm_ledger.today(choice.value)
        options.append(
            VlmOptionOut(
                id=choice,
                label=_LABELS[choice],
                available=True,
                model=endpoint.model,
                endpoint=endpoint.host,
                privacy=endpoint.privacy,
                cloud=choice is VlmBackend.cloud,
                usage_today=UsageOut(
                    calls=usage.calls, limit=endpoint.max_calls_per_day, usd=round(usage.usd, 4)
                ),
            )
        )
    status = rt.verdicts.status
    policies = len(config.policies)
    if not policies:
        note = "No policies are configured, so nothing is judged."
    elif backend is VlmBackend.none:
        note = "Off: incidents stay observed and nothing notifies."
    else:
        note = (
            "Closed incidents on cameras with a policy are judged; an alert verdict "
            "notifies per your notification rules."
        )
    return VlmSettingsOut(
        backend=backend,
        source="ui" if stored is not None and stored is backend else "config",
        config_backend=config.understanding.vlm.backend,
        frames_per_call=config.understanding.vlm.frames_per_call,
        options=options,
        worker=WorkerOut(
            running=rt.verdicts.running,
            policies=policies,
            judged=status.judged,
            confirmed=status.confirmed,
            dismissed=status.dismissed,
            undecided=status.undecided,
            note=note,
        ),
    )


@router.get("/vlm")
async def get_vlm_settings(
    request: Request, principal: Annotated[Principal, Depends(_REQUIRE_READ_CONFIG)]
) -> VlmSettingsOut:
    return await _settings(_runtime(request))


@router.put("/vlm")
async def put_vlm_settings(
    body: VlmSettingsIn,
    request: Request,
    principal: Annotated[Principal, Depends(_REQUIRE_WRITE_CONFIG)],
) -> VlmSettingsOut:
    rt = _runtime(request)
    reason = available_backends(rt.config)[body.backend]
    if reason is not None:
        raise problem(409, "Backend not configured", reason)
    before = await rt.vlm_backend()
    await rt.db.set_meta(BACKEND_META_KEY, body.backend.value)
    if before is not body.backend:
        await rt.emit(
            "vlm.backend_changed",
            {"from": before.value, "to": body.backend.value, "by": principal.username},
        )
    return await _settings(rt)


async def _assistant_settings(rt: AppRuntime) -> AssistantSettingsOut:
    config = rt.config
    stored = chat_choice.parse(await rt.db.get_meta(chat_choice.CHOICE_KEY))
    backend = chat_choice.effective(config, stored)
    configured = "none" if not config.assistant.enabled else config.assistant.backend
    local = endpoint_for(config, VlmBackend.local)
    options = [
        AssistantOptionOut(
            id="local", label="Local", available=configured != "none", model=local.model,
            privacy="Questions and what the tools find stay with your own model server.",
        ),
    ]  # fmt: skip
    cloud = config.understanding.vlm.cloud
    if cloud is None:
        option = AssistantOptionOut(
            id="cloud", label="Cloud", available=False,
            reason="add understanding.vlm.cloud (preset, model, api_key) to the config",
            privacy="When configured: questions and what the tools find go to the cloud "
            "provider you choose.",
        )  # fmt: skip
        options.append(option)
    else:
        names = "the enrolled household's names" if cloud.share_identities else "no names"
        fallback = (
            " When it cannot answer, the local model does." if cloud.api == "anthropic" else ""
        )
        option = AssistantOptionOut(
            id="cloud", label=chat_choice.cloud_name(config) or "Cloud",
            available=configured != "none", model=cloud.resolved_model,
            privacy=f"Questions and what the tools find go to {cloud.vendor}: {names}, "
            f"never a face or a frame.{fallback}",
        )  # fmt: skip
        options.append(option)
    return AssistantSettingsOut(
        backend=backend,
        source="ui" if stored is not None and stored == backend else "config",
        config_backend=configured,
        options=options,
    )


@router.get("/assistant")
async def get_assistant_settings(
    request: Request, principal: Annotated[Principal, Depends(_REQUIRE_READ_CONFIG)]
) -> AssistantSettingsOut:
    return await _assistant_settings(_runtime(request))


@router.put("/assistant")
async def put_assistant_settings(
    body: AssistantSettingsIn,
    request: Request,
    principal: Annotated[Principal, Depends(_REQUIRE_WRITE_CONFIG)],
) -> AssistantSettingsOut:
    rt = _runtime(request)
    before = (await _assistant_settings(rt)).backend
    if before == "none":
        raise problem(
            409, "Questions are off",
            "assistant.backend is none (or assistant.enabled is false) in the config",
        )  # fmt: skip
    if body.backend == "cloud" and rt.config.understanding.vlm.cloud is None:
        raise problem(
            409, "Backend not configured",
            "add understanding.vlm.cloud (preset, model, api_key) to the config",
        )  # fmt: skip
    await rt.db.set_meta(chat_choice.CHOICE_KEY, body.backend)
    if before != body.backend:
        await rt.emit(
            "assistant.backend_changed",
            {"from": before, "to": body.backend, "by": principal.username},
        )
    return await _assistant_settings(rt)
