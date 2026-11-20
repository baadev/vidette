"""Labelling clips one by one in the bot: /label (docs/label.md, In Telegram).

    /label (or its Russian word) ─▶ the review queue (vidette.label.queue: drafts waiting,
                             newest first, cameras that were replaced left out), the
                             first `review.batch` of it is the session
        one message per clip: a small H.264 video around the moment, "3 of 10", the
        model's guess in one line, buttons: ok · alert · courier · ours · animal · other
            ok        the guess is right            (the reply "N ok")
            alert     the guess if it alerts, else the only alerting scenario, else a
                      choice of them
            courier, ours, animal                   (courier_at_door, household_member,
                                                     animal)
            other     "what is it?": a few words, read as a scenario name or kept as the
                      note of `other`
        the answer is a reviewed label (the same `apply_reply` as a contact sheet's
        reply); the message is edited to "✓ courier" with one button left, ↩️ correct,
        so a second tap on an answer changes nothing; then the next clip comes
            ↩️ correct  for 48 h after the message's last answer (FIX_WINDOW_S): the six
                        buttons again; the next tap overwrites the label once, as
                        `vidette label apply DIR "N word"` would; no next clip is sent

    once a day at `review.offer_at` (09:00 to 22:00 local): "N waiting, look at K?" when
    drafts are waiting, never at night, at most once a day per chat

The session (which clips, which one is on screen) is kept in the database, so a restart
or `vidette telegram label` (a session started from the command line) continues it; the
buttons say which dataset and entry they are about, so they work on any old message too.
The answers open to correction (which message, which entry, when, whether ↩️ was tapped)
are kept there as well, one small record per chat that drops what is past the window.
Failures are logged and said in a toast, never raised into the bot's update loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

from vidette.core.config import OTHER_SCENARIO, PolicyConfig, VidetteConfig, Wake
from vidette.db import Database
from vidette.eval.dataset import UNLABELLED, DatasetError, load_dataset
from vidette.eval.devices import DeviceFilter
from vidette.ffmpeg import MediaToolError
from vidette.label import queue as review_queue
from vidette.label.feedback import FeedbackError
from vidette.label.queue import DONT_KNOW, OK, QueueItem
from vidette.telegram.api import TelegramApi, TelegramError
from vidette.telegram.excerpt import EXCERPTS, small_excerpt
from vidette.telegram.i18n import n, t

logger = logging.getLogger(__name__)

# /label, and the same in the bot's language (Telegram registers Latin commands only)
COMMAND_WORDS = frozenset({"label", "разметка"})
SESSION_KEY = "telegram.review:{chat}"
OFFER_KEY = "telegram.review_offer_day:{chat}"
OFFER_CHECK_S = 60.0
OFFER_WINDOW_MIN = 120  # an offer missed at `offer_at` still goes this long after it
PREFIX = "l"  # l:<folder>:<entry>:<code>[:<n>]
FIX = "fx"  # l:<folder>:<entry>:fx: "↩️ correct" under an answered clip
FIX_WINDOW_S = 48 * 3600  # an answer given in the bot can be corrected there this long
ANSWERS_KEY = "telegram.review_answers:{chat}"  # message → the answer given on it
GO = "lg"  # lg:<count>: the daily offer's button
CLIP_SOURCE = "clip-folder"  # events of clip folders: source_ref is the clip's path
LINE_MAX = 170  # the model's line under the guess, at most this many characters

# The buttons' scenarios, and what each means when a dataset lacks it (added on answer).
COURIER, HOUSEHOLD, ANIMAL = "courier_at_door", "household_member", "animal"
MEANINGS = {
    COURIER: "a delivery; walks up, leaves a parcel, leaves",
    HOUSEHOLD: "someone who lives here",
    ANIMAL: "an animal",
}
FIXED = {"cu": COURIER, "hh": HOUSEHOLD, "an": ANIMAL}


_TAG_RE = re.compile(r"^\s*\[[^\]]{0,80}\]\s*")  # "[passer_by vs live other] ": a note


def _short(text: str | None) -> str:
    """The model's description cut to one line a phone shows whole: without a leading
    bracketed note (deep analysis writes one), whole sentences when they fit."""
    line = _TAG_RE.sub("", " ".join((text or "").split()))
    if len(line) <= LINE_MAX:
        return line
    head = line[:LINE_MAX]
    end = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
    if end >= 20:  # a whole first sentence, even a short one, beats a cut one
        return head[: end + 1]
    return head.rsplit(" ", 1)[0].rstrip(",;:.") + "…"


class LabelReview:
    def __init__(
        self,
        config: VidetteConfig,
        db: Database,
        api: TelegramApi,
        *,
        clock: Callable[[], float],
        camera_name: Callable[[str], str],
        thread_for: Callable[[int, str], int | None],
        failed: Callable[[str, BaseException], Awaitable[None]],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        spawn: Callable[[Awaitable[Any], str], None] | None = None,
    ) -> None:
        """`spawn`: runs slow work (cutting and sending the next clip) off the caller's
        path, so a button's toast does not wait for it; None: the work is awaited."""
        telegram = config.notifications.telegram
        assert telegram is not None
        self.config = config
        self.tg = telegram
        self.settings = telegram.review
        self.db = db
        self.api = api
        self._clock = clock
        self._camera_name = camera_name
        self._thread_for = thread_for
        self._failed = failed
        self._sleep = sleep
        self._spawn = spawn
        self._lock = asyncio.Lock()
        # "what is it?" prompts waiting for a reply: (chat, prompt id) → (folder, entry,
        # clip message id, its caption). In memory: after a restart, tap "other" again.
        self._prompts: dict[tuple[int, int], tuple[int, str, int, str]] = {}

    # --- what is reviewed, and by whom ---------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self.settings.enabled and self.tg.labels and bool(self.config.clip_folders)

    def roots(self) -> list[Path]:
        return [folder.path.expanduser() for folder in self.config.clip_folders]

    def wanted(self) -> DeviceFilter:
        s = self.settings
        return DeviceFilter.of(s.quality, s.devices, retired=s.replaced)

    def chats(self) -> list[int]:
        chats = self.tg.allowed_chats
        return list(chats[:1] if self.settings.chats == "first" else chats)

    def may_review(self, chat: int) -> bool:
        return chat in self.chats()

    def waiting(self) -> list[QueueItem]:
        """The queue as it is now (blocking: reads every dataset)."""
        return review_queue.queue(self.roots(), self.wanted())

    def _policy(self, camera: str) -> PolicyConfig | None:
        found = [p for p in self.config.policies if p.cameras == "all" or camera in p.cameras]
        return next((p for p in found if p.levels), found[0] if found else None)

    def titles(self, camera: str) -> dict[str, str]:
        """Scenario → the policy's short name for it (the household's own words)."""
        policy = self._policy(camera)
        if policy is None:
            return {}
        return {sid: s.title for sid, s in policy.scenario_configs().items() if s.title}

    def title(self, scenario: str | None, camera: str) -> str:
        if scenario is None or scenario == UNLABELLED:
            return t("review.s.unlabelled")
        own = self.titles(camera).get(scenario)
        if own:
            return own
        key = f"review.s.{scenario}"
        try:
            return t(key)
        except KeyError:
            return scenario.replace("_", " ")

    def _scenarios(self, camera: str) -> dict[str, str]:
        """What an answer may need in the vocabulary: the policy's scenarios, the fixed
        buttons' ones (and `other`, added by `ensure_vocabulary`)."""
        policy = self._policy(camera)
        found = dict(MEANINGS)
        if policy is not None:
            found.update({sid: s.description for sid, s in policy.scenario_configs().items()})
        return found

    def alerting(self, camera: str, vocabulary: set[str] | None = None) -> list[str]:
        """The scenarios that alert for this camera, in the policy's order."""
        policy = self._policy(camera)
        if policy is None:
            return []
        found = [s for s in policy.scenario_configs() if policy.wake_for(s) is not Wake.never]
        return [s for s in found if vocabulary is None or s in vocabulary] or found

    # --- the session --------------------------------------------------------------------

    async def _load(self, chat: int) -> dict[str, Any] | None:
        raw = await self.db.get_meta(SESSION_KEY.format(chat=chat))
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if isinstance(data, dict) and isinstance(data.get("items"), list) else None

    async def _save(self, chat: int, session: dict[str, Any] | None) -> None:
        await self.db.set_meta(
            SESSION_KEY.format(chat=chat), "" if session is None else json.dumps(session)
        )

    def _folder(self, root: Path) -> int:
        return next(i for i, r in enumerate(self.roots()) if r == root)

    async def start(
        self, chat: int, thread: int | None, *, size: int | None = None, notify: bool = False
    ) -> int:
        """/label: continue the chat's session where it stopped, or start one with the
        newest `size` (default `review.batch`) clips. Returns how many are in it (0:
        nothing to review, said in the chat)."""
        if not self.enabled:
            await self.api.send_message(chat, t("review.off"), thread_id=thread)
            return 0
        async with self._lock:
            session = await self._load(chat)
            if session is not None and session.get("pos", 0) < len(session["items"]):
                session["thread"] = thread
                await self._show(chat, session, notify=notify)
                return len(session["items"])
            items = await asyncio.to_thread(self.waiting)
            if not items:
                await self._save(chat, None)
                await self.api.send_message(chat, t("review.empty"), thread_id=thread)
                return 0
            chosen = items[: max(1, size or self.settings.batch)]
            session = {
                "sid": secrets.token_hex(3),
                "items": [[self._folder(i.root), i.entry_id] for i in chosen],
                "pos": 0,
                "thread": thread,
                "started": self._clock(),
            }
            await self._show(chat, session, notify=notify)
            return len(chosen)

    async def _show(self, chat: int, session: dict[str, Any], *, notify: bool = False) -> None:
        """Send the session's clip at `pos`, skipping what was answered meanwhile or
        cannot be shown; at the end, say so and close the session."""
        roots = self.roots()
        thread = session.get("thread")
        thread = thread if isinstance(thread, int) else None
        items = session["items"]
        while session["pos"] < len(items):
            folder, entry_id = items[session["pos"]]
            item = None
            if isinstance(folder, int) and 0 <= folder < len(roots):
                item = await asyncio.to_thread(review_queue.find, roots[folder], str(entry_id))
            waiting = item is not None and item.clip is not None
            if waiting and item is not None:
                state = await asyncio.to_thread(review_queue.state, item.root, item.entry_id)
                waiting = state is not None and state[1]
            if waiting and item is not None:
                try:
                    sent = await self._send(chat, thread, folder, item, session, notify)
                except (MediaToolError, OSError) as exc:
                    logger.warning("review clip %s not sent: %s", item.entry_id, exc)
                else:
                    session["msg"] = sent
                    await self._save(chat, session)
                    return
            session["pos"] += 1
        await self._save(chat, None)
        left = len(await asyncio.to_thread(self.waiting))
        text = t("review.done_more", count=n("n.clips", left)) if left else t("review.done_all")
        await self.api.send_message(chat, text, thread_id=thread, silent=True)

    def caption(self, item: QueueItem, position: int, total: int) -> str:
        """Plain text (HTML-escaped): a caption read back from Telegram, which returns it
        without markup, must turn into the same caption again."""
        when = "" if item.at is None else item.at.astimezone().strftime("%d.%m %H:%M")
        head = t(
            "review.head", i=position, n=total, camera=self._camera_name(item.camera), when=when
        ).rstrip(" ·")
        if item.device is not None and item.device.quality == "weak":
            head += t("review.weak")
        line = _short(item.description)
        if item.proposal is not None:
            what = self.title(item.proposal, item.camera)
            guess = t("review.guess", what=what, line=line) if line else t(
                "review.guess_bare", what=what
            )
        elif line:
            guess = t("review.unsure", line=line)
        else:
            guess = t("review.no_guess")
        return escape(f"{head}\n{guess}".strip(), quote=False)

    def keyboard(self, folder: int, item: QueueItem) -> dict[str, Any]:
        def button(text: str, code: str) -> dict[str, str]:
            return {"text": text, "callback_data": f"{PREFIX}:{folder}:{item.entry_id}:{code}"}

        first = [button(t("review.kb.alert"), "al"), button(t("review.kb.courier"), "cu")]
        if item.proposal is not None:
            first.insert(0, button(t("review.kb.ok"), "ok"))
        second = [
            button(t("review.kb.ours"), "hh"),
            button(t("review.kb.animal"), "an"),
            button(t("review.kb.other"), "ot"),
        ]
        return {"inline_keyboard": [first, second]}

    def picker(self, folder: int, item: QueueItem, choices: list[str]) -> dict[str, Any]:
        rows: list[list[dict[str, str]]] = []
        for index, scenario in enumerate(choices):
            if index % 2 == 0:
                rows.append([])
            rows[-1].append(
                {
                    "text": self.title(scenario, item.camera),
                    "callback_data": f"{PREFIX}:{folder}:{item.entry_id}:s:{index}",
                }
            )
        back = f"{PREFIX}:{folder}:{item.entry_id}:bk"
        rows.append([{"text": t("review.kb.back"), "callback_data": back}])
        return {"inline_keyboard": rows}

    async def _send(
        self,
        chat: int,
        thread: int | None,
        folder: int,
        item: QueueItem,
        session: dict[str, Any],
        notify: bool,
    ) -> int:
        assert item.clip is not None
        row = await self.db.get_event_by_source(CLIP_SOURCE, str(item.clip))
        small = await small_excerpt(
            item.clip, self.config.storage.media_dir / EXCERPTS,
            name=f"review-{item.camera}-{item.entry_id}", row=row,
            pad=self.tg.seconds("clip_pad"), longest=self.settings.clip_max_s,
        )  # fmt: skip
        data = await asyncio.to_thread(small.path.read_bytes)
        size = (small.width, small.height) if small.width and small.height else None
        sent = await self.api.send_video(
            chat, (f"{item.entry_id}.mp4", data, "video/mp4"),
            caption=self.caption(item, session["pos"] + 1, len(session["items"])),
            reply_markup=self.keyboard(folder, item), thread_id=thread,
            silent=not (notify and session["pos"] == 0), size=size, duration=small.duration,
        )  # fmt: skip
        message_id = sent.get("message_id")
        if not isinstance(message_id, int):
            raise OSError("Telegram did not say which message the clip is")
        return message_id

    async def _later(self, work: Awaitable[Any], what: str) -> None:
        if self._spawn is None:
            await work
        else:
            self._spawn(work, what)

    async def _next(self, chat: int, message_id: int) -> None:
        """The clip on screen was answered: the next one (only when `message_id` is the
        session's current clip; answers to older messages do not move it)."""
        async with self._lock:
            session = await self._load(chat)
            if session is None or session.get("msg") != message_id:
                return
            session["pos"] = int(session.get("pos", 0)) + 1
            session.pop("msg", None)
            await self._show(chat, session)

    # --- answers ------------------------------------------------------------------------

    async def button(self, chat: int, message: Mapping[str, Any], data: str) -> str | None:
        """A press on a review button; returns the toast."""
        parts = data.split(":")
        if parts[0] == GO:
            return await self._go(chat, message, parts)
        if len(parts) < 4 or not parts[1].isdigit():
            return None
        folder, entry_id, code = int(parts[1]), parts[2], parts[3]
        roots = self.roots()
        message_id = message.get("message_id")
        if folder >= len(roots) or not isinstance(message_id, int):
            return t("review.gone")
        root = roots[folder]
        toast, moved = await self._press(chat, message, folder, root, entry_id, code, parts)
        if moved:
            await self._later(self._next(chat, message_id), "review: next clip")
        return toast

    async def _press(
        self,
        chat: int,
        message: Mapping[str, Any],
        folder: int,
        root: Path,
        entry_id: str,
        code: str,
        parts: list[str],
    ) -> tuple[str | None, bool]:
        """(toast, whether the clip on screen got its answer)."""
        message_id = message.get("message_id")
        assert isinstance(message_id, int)
        caption = escape(str(message.get("caption") or ""), quote=False)
        async with self._lock:
            item = await asyncio.to_thread(review_queue.find, root, entry_id)
            state = await asyncio.to_thread(review_queue.state, root, entry_id)
            if item is None or state is None:
                await self._close(chat, message_id, caption, None)
                return t("review.gone"), False
            scenario, waiting = state
            given = None if waiting else await self._given(chat, message_id, folder, entry_id)
            if code == FIX:
                return await self._reopen(chat, message_id, folder, item, waiting, given), False
            correcting = given is not None and given.get("fix") is True
            if not waiting and not correcting:  # a second tap, or answered elsewhere
                what = self.title(scenario, item.camera)
                fix = None if given is None else (folder, entry_id)
                await self._close(chat, message_id, caption, what, fix=fix)
                return t("review.already", what=what), False
            if code == "ot":
                await self._ask(chat, message, folder, entry_id, caption)
                return t("review.write"), False
            if code == "bk":
                await self.api.edit_message_reply_markup(
                    chat, message_id, self.keyboard(folder, item)
                )
                return None, False
            word = await self._word(chat, message_id, folder, item, code, parts)
            if word is None or word.startswith("!"):
                return (None if word is None else word[1:]), False
            return await self._record(
                chat, message_id, caption, folder, item, word, note=None, again=correcting
            )

    async def _word(
        self,
        chat: int,
        message_id: int,
        folder: int,
        item: QueueItem,
        code: str,
        parts: list[str],
    ) -> str | None:
        """The answer a button stands for; "!<toast>" when it is not an answer yet (a
        choice to make), None for an unknown button."""
        if code == "ok":
            return OK if item.proposal is not None else "!" + t("review.no_guess_toast")
        if code in FIXED:
            return FIXED[code]
        vocabulary, alert_on = await asyncio.to_thread(self._vocabulary, item.root)
        choices = self.alerting(item.camera, vocabulary) or alert_on
        if code == "s" and len(parts) == 5 and parts[4].isdigit():
            index = int(parts[4])
            return choices[index] if index < len(choices) else "!" + t("review.gone")
        if code != "al":
            return None
        if item.proposal is not None and item.proposal in choices:
            return OK
        if len(choices) == 1:
            return choices[0]
        if not choices:
            return "!" + t("review.no_alerts")
        await self.api.edit_message_reply_markup(
            chat, message_id, self.picker(folder, item, choices)
        )
        return "!" + t("review.which")

    @staticmethod
    def _vocabulary(root: Path) -> tuple[set[str], list[str]]:
        """The dataset's scenarios, and what its first policy alerts on (the choice of
        alerts when no policy of the service has levels)."""
        try:
            labels = load_dataset(root).labels
        except DatasetError:
            return set(), []
        first = next(iter(labels.policies.values()), None)
        return set(labels.scenarios), [] if first is None else list(first.alert_on)

    async def _record(
        self,
        chat: int,
        message_id: int,
        caption: str,
        folder: int,
        item: QueueItem,
        word: str,
        *,
        note: str | None,
        again: bool = False,
    ) -> tuple[str, bool]:
        """Write the answer (`again`: a correction of the one given on this message) and
        close the clip's message; (toast, whether the next clip is due: a first answer)."""
        try:
            answered = await asyncio.to_thread(
                review_queue.answer, item.root, item.entry_id, word,
                scenarios=self._scenarios(item.camera), note=note, again=again,
            )  # fmt: skip
        except FeedbackError as exc:
            logger.warning("review answer for %s not written: %s", item.entry_id, exc)
            return t("review.failed"), False
        what = self.title(answered.scenario, item.camera)
        if note and answered.scenario in (OTHER_SCENARIO, UNLABELLED):
            what = f"{what}: {note}"
        if not answered.already:  # the window to correct it starts now; ↩️ is closed again
            await self._remember(chat, message_id, folder, item.entry_id)
        given = await self._given(chat, message_id, folder, item.entry_id)
        await self._close(
            chat, message_id, caption, what, fix=None if given is None else (folder, item.entry_id)
        )
        if again:
            return t("review.fixed", what=what), False
        return t("review.saved", what=what), not answered.already

    async def _close(
        self,
        chat: int,
        message_id: int,
        caption: str,
        what: str | None,
        *,
        fix: tuple[int, str] | None = None,
    ) -> None:
        """The clip's message with "✓ what" under the caption and no answer buttons; one
        button, ↩️ correct, while the answer may still be corrected (`fix`: folder, entry)."""
        lines = [line for line in caption.split("\n") if not line.startswith("✓ ")]
        if what is not None:
            lines.append(escape(t("review.answered", what=what), quote=False))
        markup = None
        if fix is not None:
            data = f"{PREFIX}:{fix[0]}:{fix[1]}:{FIX}"
            markup = {"inline_keyboard": [[{"text": t("review.kb.fix"), "callback_data": data}]]}
        try:
            await self.api.edit_message_caption(
                chat, message_id, "\n".join(lines).strip(), reply_markup=markup
            )
        except TelegramError as exc:
            logger.info("review message %s not edited: %s", message_id, exc)

    # --- correcting an answer -----------------------------------------------------------

    async def _answers(self, chat: int) -> dict[str, dict[str, Any]]:
        """The chat's answers that may still be corrected: message id → {"f": folder, "e":
        entry, "at": when it was answered, "fix": ↩️ was tapped, the buttons are back}.
        Answers older than FIX_WINDOW_S drop out here."""
        raw = await self.db.get_meta(ANSWERS_KEY.format(chat=chat))
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        now = self._clock()
        return {
            key: value
            for key, value in data.items()
            if isinstance(value, dict)
            and isinstance(value.get("at"), int | float)
            and now - value["at"] <= FIX_WINDOW_S
        }

    async def _given(
        self, chat: int, message_id: int, folder: int, entry_id: str
    ) -> dict[str, Any] | None:
        """The answer given on this message, while it may still be corrected."""
        found = (await self._answers(chat)).get(str(message_id))
        if found is None or found.get("f") != folder or found.get("e") != entry_id:
            return None
        return found

    async def _remember(
        self,
        chat: int,
        message_id: int,
        folder: int,
        entry_id: str,
        *,
        at: float | None = None,
        fix: bool = False,
    ) -> None:
        answers = await self._answers(chat)
        answers[str(message_id)] = {
            "f": folder, "e": entry_id, "at": self._clock() if at is None else at, "fix": fix,
        }  # fmt: skip
        await self.db.set_meta(ANSWERS_KEY.format(chat=chat), json.dumps(answers))

    async def _reopen(
        self,
        chat: int,
        message_id: int,
        folder: int,
        item: QueueItem,
        waiting: bool,
        given: Mapping[str, Any] | None,
    ) -> str | None:
        """↩️ correct: the six buttons again, while the answer may be corrected; the next
        tap is a correction (once: it closes the message again)."""
        if not waiting:
            if given is None:  # past the window, or answered before ↩️ existed
                await self.api.edit_message_reply_markup(chat, message_id, None)
                return t("review.fix_late", hours=FIX_WINDOW_S // 3600)
            await self._remember(
                chat, message_id, folder, item.entry_id, at=float(given["at"]), fix=True
            )
        await self.api.edit_message_reply_markup(chat, message_id, self.keyboard(folder, item))
        return None if waiting else t("review.fix_pick")

    async def _ask(
        self, chat: int, message: Mapping[str, Any], folder: int, entry_id: str, caption: str
    ) -> None:
        thread = message.get("message_thread_id")
        clip_id = message.get("message_id")
        assert isinstance(clip_id, int)
        sent = await self.api.send_message(
            chat, t("review.prompt"), thread_id=thread if isinstance(thread, int) else None,
            reply_to=clip_id,
            reply_markup={"force_reply": True, "selective": True,
                          "input_field_placeholder": t("review.prompt_hint")},
        )  # fmt: skip
        prompt = sent.get("message_id")
        if isinstance(prompt, int):
            self._prompts[(chat, prompt)] = (folder, entry_id, clip_id, caption)

    async def reply(self, message: Mapping[str, Any]) -> bool:
        """A reply to "what is it?": the answer for that clip. False: not ours."""
        chat = (message.get("chat") or {}).get("id")
        replied = message.get("reply_to_message")
        text = message.get("text")
        if not isinstance(chat, int) or not isinstance(replied, Mapping):
            return False
        key = (chat, replied.get("message_id"))
        if not isinstance(key[1], int) or key not in self._prompts or not isinstance(text, str):
            return False
        folder, entry_id, clip_id, caption = self._prompts.pop((chat, key[1]))
        roots = self.roots()
        if folder >= len(roots):
            return True
        async with self._lock:
            item = await asyncio.to_thread(review_queue.find, roots[folder], entry_id)
            if item is None:
                return True
            state = await asyncio.to_thread(review_queue.state, item.root, entry_id)
            given = None
            if state is not None and not state[1]:
                given = await self._given(chat, clip_id, folder, entry_id)
            again = given is not None and given.get("fix") is True
            try:
                labels = (await asyncio.to_thread(load_dataset, item.root)).labels
            except DatasetError as exc:
                logger.warning("review answer for %s not written: %s", entry_id, exc)
                return True
            word, note = review_queue.text_answer(text, labels, self.titles(item.camera))
            if word == OK and item.proposal is None:
                word = DONT_KNOW
            _toast, moved = await self._record(
                chat, clip_id, caption, folder, item, word, note=note, again=again
            )
        if moved:
            await self._later(self._next(chat, clip_id), "review: next clip")
        return True

    # --- the daily offer ----------------------------------------------------------------

    async def _go(self, chat: int, message: Mapping[str, Any], parts: list[str]) -> str | None:
        count = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else None
        message_id = message.get("message_id")
        if isinstance(message_id, int):
            try:
                await self.api.edit_message_reply_markup(chat, message_id, None)
            except TelegramError as exc:
                logger.info("offer %s not edited: %s", message_id, exc)
        thread = message.get("message_thread_id")
        where = thread if isinstance(thread, int) else None
        await self._later(self.start(chat, where, size=count), "review")
        return t("review.starting")

    async def offer_loop(self) -> None:
        if not self.enabled or self.settings.offer <= 0:
            return
        while True:
            await self._sleep(OFFER_CHECK_S)
            try:
                await self.offer()
            except Exception as exc:
                await self._failed("review offer", exc)

    async def offer(self) -> int:
        """At `offer_at` (and up to two hours after, never before 09:00 local time): one
        message per reviewing chat a day, only when clips wait. Returns how many went."""
        local = datetime.fromtimestamp(self._clock())
        minutes = local.hour * 60 + local.minute
        start = self.settings.offer_minutes
        if not start <= minutes < min(start + OFFER_WINDOW_MIN, 24 * 60):
            return 0
        day = local.date().isoformat()
        sent = 0
        waiting: list[QueueItem] | None = None
        for chat in self.chats():
            key = OFFER_KEY.format(chat=chat)
            if await self.db.get_meta(key) == day:
                continue
            await self.db.set_meta(key, day)  # before sending: never twice in a day
            session = await self._load(chat)
            if session is not None and session.get("pos", 0) < len(session["items"]):
                continue  # one is under way
            if waiting is None:
                waiting = await asyncio.to_thread(self.waiting)
            if not waiting:
                continue
            count = min(self.settings.offer, len(waiting))
            await self.api.send_message(
                chat, t("review.offer", count=n("n.clips", len(waiting)), n=count),
                thread_id=self._thread_for(chat, "alerts"), silent=True,
                reply_markup={"inline_keyboard": [[
                    {"text": t("review.kb.go", n=count), "callback_data": f"{GO}:{count}"}
                ]]},
            )  # fmt: skip
            sent += 1
        return sent
