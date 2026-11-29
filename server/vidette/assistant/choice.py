"""Who answers the questions in the chat: the local model or the cloud one (ADR-0044).

The config's `assistant.backend` is the default; the bot's /chat buttons and
`PUT /api/v1/settings/assistant` store a choice in the database's meta table
(`assistant.backend`), which wins until changed again. A stored `cloud` without a cloud
section in the config is ignored, and `none` in the config is never overridden: questions
that are off in the config stay off.
"""

from __future__ import annotations

from typing import Literal

from vidette.core.config import VidetteConfig
from vidette.vlm.budget import MetaStore

CHOICE_KEY = "assistant.backend"  # "local" | "cloud"; "" or missing: the config's

Choice = Literal["local", "cloud"]
Backend = Literal["local", "cloud", "none"]


def parse(value: str | None) -> Choice | None:
    if value == "local":
        return "local"
    if value == "cloud":
        return "cloud"
    return None


def effective(config: VidetteConfig, stored: Choice | None) -> Backend:
    """The stored choice when it can be honoured, else the config's."""
    configured = config.assistant.backend
    if not config.assistant.enabled or configured == "none":
        return "none"
    if stored == "cloud" and config.understanding.vlm.cloud is None:
        return configured
    return stored or configured


async def current(config: VidetteConfig, store: MetaStore | None) -> Backend:
    stored = parse(await store.get_meta(CHOICE_KEY)) if store is not None else None
    return effective(config, stored)


def cloud_name(config: VidetteConfig) -> str | None:
    """What the cloud choice is called on a button: Claude for the anthropic preset, the
    vendor otherwise; None without a cloud section."""
    cloud = config.understanding.vlm.cloud
    if cloud is None:
        return None
    return "Claude" if cloud.api == "anthropic" else cloud.vendor
