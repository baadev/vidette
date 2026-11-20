"""The setup checklist: what a new install still needs before it guards anything.

`GET /api/v1/setup` (read:config) answers in facts, one step each: is there a camera, is
something judging the clips, are there rules, does an alert reach anyone, are the people
of the house known. The web app shows it as a checklist on first run and keeps the
"who is told" part as the plain-language notification summary. Read-only: steps that
still live in the config file say so (`where: "config"`), honestly, instead of offering
a button that does nothing.
"""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from vidette.auth.deps import require_scope
from vidette.auth.service import Principal
from vidette.core.config import AuthMode, VlmBackend
from vidette.runtime import AppRuntime

router = APIRouter(prefix="/api/v1/setup", tags=["setup"])

_READ = require_scope("read:config")


class StepOut(BaseModel):
    id: Literal["camera", "judge", "rules", "alerts", "people"]
    done: bool
    optional: bool = False
    # app: done on a page of the web app (`link`); config: still set in the config file
    where: Literal["app", "config"]
    link: str | None = None
    docs: str | None = None
    facts: dict[str, int | str | bool | None] = Field(default_factory=dict)


class TelegramOut(BaseModel):
    configured: bool
    running: bool
    recipients: int
    language: str | None = None
    digest_at: str | None = None
    alerts_sent: int = 0
    last_error: bool = False  # the text stays in the system log, not in the app


class NotificationsOut(BaseModel):
    telegram: TelegramOut
    web_push: int  # browsers subscribed
    channels: list[str]  # other configured channels (webhook, apprise), by name
    rules: int


class SetupOut(BaseModel):
    steps: list[StepOut]
    todo: int  # required steps still open
    complete: bool
    # the language people of this install read (the bot's); None: the browser decides
    language: str | None
    auth_off: bool
    notifications: NotificationsOut


def _runtime(request: Request) -> AppRuntime:
    return cast(AppRuntime, request.app.state.runtime)


@router.get("")
async def setup(request: Request, principal: Annotated[Principal, Depends(_READ)]) -> SetupOut:
    rt = _runtime(request)
    config = rt.config
    backend = await rt.vlm_backend()
    telegram = config.notifications.telegram
    recipients = 0
    if telegram is not None and telegram.enabled:
        recipients = 1 if telegram.recipients == "first" else len(telegram.allowed_chats)
    pushes = len(await rt.db.list_push_subscriptions())
    channels = sorted(config.notifications.channels)
    cameras = len(config.clip_folders) + (0 if config.frigate is None else 1)
    people = 0
    if rt.people_store is not None:
        try:
            people = len(rt.people_store.people())
        except Exception:  # an unreadable folder is the People page's story, not this one
            people = 0
    told = recipients > 0 or pushes > 0 or bool(config.notifications.rules)
    steps = [
        StepOut(
            id="camera",
            done=cameras > 0,
            where="app",
            link="#/cameras",
            docs="docs/cameras-in-the-app.md",
            facts={"cameras": cameras, "frigate": config.frigate is not None},
        ),
        StepOut(
            id="judge",
            done=backend is not VlmBackend.none,
            where="app",
            link="#/system",
            docs="docs/vlm.md",
            facts={"backend": backend.value},
        ),
        StepOut(
            id="rules",
            done=bool(config.policies),
            where="config",
            docs="docs/configuration.md",
            facts={"policies": len(config.policies)},
        ),
        StepOut(
            id="alerts",
            done=told,
            where="config" if recipients == 0 else "app",
            link="#/system",
            docs="docs/telegram.md",
            facts={"telegram": recipients, "web_push": pushes},
        ),
        StepOut(
            id="people",
            done=people > 0,
            optional=True,
            where="app",
            link="#/people",
            docs="docs/people.md",
            facts={"enabled": config.people.enabled, "people": people},
        ),
    ]
    todo = sum(1 for step in steps if not step.done and not step.optional)
    status = None if rt.telegram is None else rt.telegram.status
    return SetupOut(
        steps=steps,
        todo=todo,
        complete=todo == 0,
        language=None if telegram is None else telegram.language,
        auth_off=config.server.auth.mode is AuthMode.none,
        notifications=NotificationsOut(
            telegram=TelegramOut(
                configured=telegram is not None,
                running=status is not None and status.polling,
                recipients=recipients,
                language=None if telegram is None else telegram.language,
                digest_at=None if telegram is None else telegram.digest_at,
                alerts_sent=0 if status is None else status.alerts_sent,
                last_error=status is not None and status.last_error is not None,
            ),
            web_push=pushes,
            channels=channels,
            rules=len(config.notifications.rules),
        ),
    )
