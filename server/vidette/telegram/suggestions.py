"""Proposed policy rules in the bot (ADR-0033): Apply / Not needed, and Undo after Apply.

    a rating ─▶ check(): vidette.preferences.suggest.find over the ratings of
                `suggest_window` ─▶ at most one proposal open at a time, sent between
                09:00 and 22:00 to the first allowed chat, alerts topic, silently
    ✅ Apply      ─▶ the rule written into the config file (vidette.preferences.apply:
                    backed up, validated, atomic), added to the running config, logged,
                    a `preferences.rule_applied` system event; the message says so and
                    keeps one button, ↩️ Undo
    Not needed   ─▶ kept as declined: proposed again only when twice as many ratings
                    say the same
    ↩️ Undo       ─▶ the rule taken back out of the file (backed up again) and the
                    running config

Callback data: `s:<id>:a` (apply), `s:<id>:n` (not needed), `s:<id>:u` (undo), with
`<id>` a short hash of the key; the record lives in meta `preferences.suggestion:<id>`.
Nothing here can fail an alert or the poller: errors are said on the message and logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from vidette.core.config import PolicyConfig, VidetteConfig
from vidette.db import Database
from vidette.preferences.apply import ApplyError, add_rule, remove_rule
from vidette.preferences.memory import PreferenceMemory
from vidette.preferences.suggest import META_PREFIX, Record, Suggestion, find, worth_asking
from vidette.telegram import text as say
from vidette.telegram.api import TelegramApi, TelegramError
from vidette.telegram.i18n import t

logger = logging.getLogger(__name__)

PREFIX = "s"
PENDING_KEY = "preferences.suggestion.open"  # the id of the proposal waiting for a tap
ASK_HOURS = (9, 22)  # a proposal is sent between these local hours only
OPEN_FOR_S = 7 * 86400  # an unanswered proposal holds back the next one this long
EmitCallback = Callable[[str, dict[str, Any]], Awaitable[None]]


def short_id(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:10]


class SuggestionDesk:
    def __init__(
        self,
        config: VidetteConfig,
        db: Database,
        api: TelegramApi,
        *,
        clock: Callable[[], float],
        thread_for: Callable[[int, str], int | None],
        camera_name: Callable[[str], str],
        scenario_title: Callable[[str, str], str],
        emit: EmitCallback,
        config_path: Path | None = None,
        preferences: PreferenceMemory | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.api = api
        self._clock = clock
        self._thread_for = thread_for
        self._camera_name = camera_name
        self._scenario_title = scenario_title
        self._emit = emit
        self.config_path = config_path
        self._preferences = preferences
        self._lock = asyncio.Lock()

    @property
    def chat(self) -> int:
        telegram = self.config.notifications.telegram
        assert telegram is not None
        return telegram.allowed_chats[0]

    def _policy(self, name: str) -> PolicyConfig | None:
        return next((p for p in self.config.policies if p.name == name), None)

    async def _record(self, ident: str) -> Record | None:
        return Record.loads(await self.db.get_meta(META_PREFIX + ident))

    async def _keep(self, ident: str, record: Record) -> None:
        await self.db.set_meta(META_PREFIX + ident, record.dumps())

    async def check(self) -> Suggestion | None:
        """Propose the strongest suggestion worth asking, when none is open; the one
        proposed, or None."""
        settings = self.config.understanding.preferences
        if not (settings.enabled and settings.suggest):
            return None
        now = self._clock()
        if not ASK_HOURS[0] <= datetime.fromtimestamp(now).hour < ASK_HOURS[1]:
            return None
        async with self._lock:
            pending = await self.db.get_meta(PENDING_KEY)
            if pending:
                record = await self._record(pending)
                if (
                    record is not None
                    and record.status == "proposed"
                    and now - record.at < OPEN_FOR_S
                ):
                    return None
            rows = await self.db.feedback_events(since_ts=now - settings.suggest_window_s)
            for suggestion in find(self.config, rows, now=now):
                ident = short_id(suggestion.key)
                if not worth_asking(suggestion, await self._record(ident)):
                    continue
                await self._propose(ident, suggestion)
                return suggestion
        return None

    def _what(self, suggestion: Suggestion) -> tuple[str, str]:
        return (
            self._camera_name(suggestion.camera),
            self._scenario_title(suggestion.policy, suggestion.scenario),
        )

    async def _propose(self, ident: str, suggestion: Suggestion) -> None:
        camera, scenario = self._what(suggestion)
        settings = self.config.understanding.preferences
        text = say.suggestion_text(
            camera=camera, scenario=scenario, daypart=suggestion.daypart,
            hours=suggestion.hours, rated=suggestion.rated,
            days=round(settings.suggest_window_s / 86400), reasons_given=suggestion.reasons,
        )  # fmt: skip
        markup = {
            "inline_keyboard": [
                [
                    {"text": t("kb.apply"), "callback_data": f"{PREFIX}:{ident}:a"},
                    {"text": t("kb.not_needed"), "callback_data": f"{PREFIX}:{ident}:n"},
                ]
            ]
        }
        sent = await self.api.send_message(
            self.chat, text, thread_id=self._thread_for(self.chat, "alerts"),
            reply_markup=markup, silent=True,
        )  # fmt: skip
        message_id = sent.get("message_id")
        record = Record(
            status="proposed",
            suggestion=_as_dict(suggestion),
            at=self._clock(),
            message={"chat": self.chat, "message_id": message_id}
            if isinstance(message_id, int)
            else None,
        )
        await self._keep(ident, record)
        await self.db.set_meta(PENDING_KEY, ident)
        logger.info(
            "suggested: %s to the digest (%d rated, none useful)", suggestion.key, suggestion.rated
        )

    async def button(self, chat: int, message: Mapping[str, Any], data: str) -> str | None:
        """A tap on Apply, Not needed or Undo; returns the toast."""
        parts = data.split(":")
        if len(parts) != 3 or parts[2] not in ("a", "n", "u"):
            return None
        ident, action = parts[1], parts[2]
        async with self._lock:
            record = await self._record(ident)
            if record is None or chat != (record.message or {}).get("chat", self.chat):
                return t("suggest.gone")
            suggestion = record.as_suggestion()
            camera, scenario = self._what(suggestion)
            when = say.suggestion_when(suggestion.daypart, suggestion.hours)
            message_id = message.get("message_id")
            if action == "n" and record.status == "proposed":
                record.status, record.answered_at, record.by = "declined", self._clock(), "telegram"
                await self._keep(ident, record)
                await self._close(ident)
                said = t("suggest.declined")
                await self._edit(chat, message_id, said, None)
                return said
            if action == "a" and record.status in ("proposed", "failed"):
                return await self._apply(ident, record, suggestion, chat, message_id,
                                         camera=camera, scenario=scenario, when=when)  # fmt: skip
            if action == "u" and record.status == "applied":
                return await self._undo(ident, record, suggestion, chat, message_id,
                                        camera=camera, scenario=scenario, when=when)  # fmt: skip
            return t("suggest.gone")

    async def _apply(
        self,
        ident: str,
        record: Record,
        suggestion: Suggestion,
        chat: int,
        message_id: object,
        *,
        camera: str,
        scenario: str,
        when: str,
    ) -> str:
        rule = suggestion.rule()
        policy = self._policy(suggestion.policy)
        try:
            if policy is None:
                raise ApplyError(f"policy '{suggestion.policy}' is not in the config any more")
            if self.config_path is None:
                raise ApplyError("the service was started without a config file")
            backup = await asyncio.to_thread(add_rule, self.config_path, policy.name, rule)
        except ApplyError as exc:
            record.status, record.error = "failed", str(exc)[:300]
            await self._keep(ident, record)
            logger.warning("suggestion %s not applied: %s", suggestion.key, exc)
            said = t("suggest.failed", error=str(exc)[:200])
            await self._edit(chat, message_id, said, self._keyboard(ident, "a"))
            return said[:190]
        policy.digest_only.append(rule)  # the running service, at once
        record.status, record.answered_at, record.by = "applied", self._clock(), "telegram"
        record.backup, record.error = str(backup), None
        await self._keep(ident, record)
        await self._close(ident)
        logger.warning(
            "policy %s changed on the household's tap: digest_only %s; the previous config "
            "is %s",
            policy.name, rule.model_dump(mode="json", exclude_none=True), backup,
        )  # fmt: skip
        await self._emit(
            "preferences.rule_applied",
            {"policy": policy.name, "scenario": rule.scenario, "cameras": rule.cameras,
             "hours": rule.hours, "backup": backup.name},
        )  # fmt: skip
        self._forget()
        said = t("suggest.applied", scenario=scenario, when=when, camera=camera)
        await self._edit(chat, message_id, said, self._keyboard(ident, "u"))
        return said[:190]

    async def _undo(
        self,
        ident: str,
        record: Record,
        suggestion: Suggestion,
        chat: int,
        message_id: object,
        *,
        camera: str,
        scenario: str,
        when: str,
    ) -> str:
        rule = suggestion.rule()
        policy = self._policy(suggestion.policy)
        try:
            if policy is None or self.config_path is None:
                raise ApplyError("the policy or the config file is gone")
            backup = await asyncio.to_thread(remove_rule, self.config_path, policy.name, rule)
        except ApplyError as exc:
            logger.warning("suggestion %s not undone: %s", suggestion.key, exc)
            return t("suggest.failed", error=str(exc)[:160])[:190]
        with contextlib.suppress(ValueError):
            policy.digest_only.remove(rule)
        record.status, record.answered_at = "declined", self._clock()
        record.backup = str(backup)
        await self._keep(ident, record)
        logger.warning(
            "policy %s changed on the household's tap: digest_only %s taken back; the "
            "previous config is %s",
            policy.name, rule.model_dump(mode="json", exclude_none=True), backup,
        )  # fmt: skip
        await self._emit(
            "preferences.rule_undone",
            {"policy": policy.name, "scenario": rule.scenario, "backup": backup.name},
        )
        said = t("suggest.undone", scenario=scenario, when=when, camera=camera)
        await self._edit(chat, message_id, said, None)
        return said[:190]

    def _forget(self) -> None:
        if self._preferences is not None:
            self._preferences.forget()

    async def _close(self, ident: str) -> None:
        if await self.db.get_meta(PENDING_KEY) == ident:
            await self.db.set_meta(PENDING_KEY, "")

    @staticmethod
    def _keyboard(ident: str, action: str) -> dict[str, Any]:
        label = t("kb.cal_undo") if action == "u" else t("kb.apply")
        return {
            "inline_keyboard": [[{"text": label, "callback_data": f"{PREFIX}:{ident}:{action}"}]]
        }

    async def _edit(
        self, chat: int, message_id: object, text: str, markup: dict[str, Any] | None
    ) -> None:
        if not isinstance(message_id, int):
            return
        with contextlib.suppress(TelegramError):
            await self.api.edit_message_text(chat, message_id, text, reply_markup=markup)


def _as_dict(suggestion: Suggestion) -> dict[str, Any]:
    return {
        "policy": suggestion.policy,
        "scenario": suggestion.scenario,
        "camera": suggestion.camera,
        "daypart": suggestion.daypart,
        "hours": suggestion.hours,
        "rated": suggestion.rated,
        "actionable": suggestion.actionable,
        "reasons": dict(suggestion.reasons),
        "events": list(suggestion.events),
    }
