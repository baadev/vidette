"""The paid model's daily cap as a question, and the switch that turns it off (ADR-0028).

With `understanding.vlm.cloud.on_budget: ask` and the Telegram bot configured:

    a priced cloud call ─▶ the day's spend reaches max_usd_per_day
        ─▶ once that day: the bot asks the owner (the first allowed chat), with two
           buttons, «Продолжать» / «Выключить платную модель»
        keep going ─▶ nothing changes, no more questions that day
        switch off ─▶ `vlm.cloud.off` in the database: every call to the paid model is a
                      `VlmError("off")` until it is switched on again (survives restarts),
                      so a clip routed to the cloud is judged by the local model instead
                      (ADR-0026's fallback) and a System-page choice of the cloud judges
                      locally
        no answer  ─▶ it keeps judging up to ASK_HARD_STOP_TIMES the cap (the endpoint's
                      `max_usd_per_day`), then stops until midnight, as `on_budget: stop`
                      does at the cap

Only the live judge's spend (the ledger's `cloud` day) is watched: deep analysis on the
cloud counts apart and stops at the safety stop. The off switch covers every paid call.
Nothing here ever raises into a verdict: a question that cannot be sent is tried again
after `RETRY_ASK_S` with the next priced call.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

from vidette.vlm.budget import DayUsage, MetaStore, UsageLedger

logger = logging.getLogger(__name__)

OFF_KEY = "vlm.cloud.off"  # {"at": ts, "by": who}; "" when on
ASKED_KEY = "vlm.cloud.asked"  # the day's question: {"day", "at", "usd", "cap", ...}
RETRY_ASK_S = 300.0  # a question Telegram did not take goes again after this long
PAID = "cloud"  # the live judge's day in the ledger

Answer = Literal["continue"]


@dataclass(frozen=True)
class OverCap:
    """The question of one day: what was spent when the cap was crossed."""

    day: str
    usd: float
    cap: float
    hard_stop: float
    model: str
    at: float
    answer: str | None = None  # "continue" once someone said so
    answered_at: float | None = None

    def record(self) -> dict[str, Any]:
        return {
            "day": self.day, "usd": round(self.usd, 4), "cap": self.cap,
            "hard_stop": self.hard_stop, "model": self.model, "at": self.at,
            "answer": self.answer, "answered_at": self.answered_at,
        }  # fmt: skip

    @classmethod
    def from_record(cls, data: object) -> OverCap | None:
        if not isinstance(data, dict):
            return None
        try:
            return cls(
                day=str(data["day"]), usd=float(data["usd"]), cap=float(data["cap"]),
                hard_stop=float(data["hard_stop"]), model=str(data.get("model") or ""),
                at=float(data["at"]), answer=data.get("answer"),
                answered_at=data.get("answered_at"),
            )  # fmt: skip
        except (KeyError, TypeError, ValueError):
            return None


Ask = Callable[[OverCap], Awaitable[None]]


def is_paid(backend: str) -> bool:
    """A ledger day of the cloud: the live judge's, or one kept apart (`deep-cloud`)."""
    return backend == PAID or backend.endswith("-" + PAID)


def hhmm(ts: float, now: float) -> str:
    """`21:40` today, `19.11 21:40` another day (local time)."""
    at = datetime.fromtimestamp(ts)
    same = datetime.fromtimestamp(now).date() == at.date()
    return f"{at:%H:%M}" if same else f"{at:%d.%m %H:%M}"


class CloudSwitch:
    """See the module docstring. `ask` is set by the bot; without it nobody is asked and
    the endpoint's safety stop is the only stop (the config only asks when a bot exists,
    `VidetteConfig.asks_over_budget`)."""

    def __init__(
        self,
        store: MetaStore,
        *,
        model: str = "",
        cap: float | None = None,
        hard_stop: float | None = None,
        asks: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self.model = model
        self.cap = cap
        self.hard_stop = hard_stop
        self.asks = asks and cap is not None
        self._clock = clock
        self.ask: Ask | None = None
        self._off: dict[str, Any] | None = None
        self._question: OverCap | None = None
        self._retry_at = 0.0
        self._asking = False
        self._tasks: set[asyncio.Task[None]] = set()

    async def load(self) -> None:
        """The switch and today's question as stored (call once the database is open)."""
        self._off = _json(await self._store.get_meta(OFF_KEY))
        self._question = OverCap.from_record(_json(await self._store.get_meta(ASKED_KEY)))

    # --- the off switch ---------------------------------------------------------------

    @property
    def off(self) -> dict[str, Any] | None:
        """{"at": ts, "by": who} while the paid model is switched off, else None."""
        return self._off

    def off_reason(self) -> str | None:
        """Why no paid call may be made, for the error and the log; None while on."""
        if self._off is None:
            return None
        at = self._off.get("at")
        when = hhmm(float(at), self._clock()) if isinstance(at, int | float) else "?"
        return f"switched off by the owner at {when}"

    async def switch_off(self, by: str) -> None:
        self._off = {"at": self._clock(), "by": by}
        await self._store.set_meta(OFF_KEY, json.dumps(self._off))
        logger.warning("the paid model is switched off (%s): the local model judges", by)

    async def switch_on(self, by: str) -> None:
        self._off = None
        await self._store.set_meta(OFF_KEY, "")
        logger.warning("the paid model is switched on again (%s)", by)

    # --- the day's question ------------------------------------------------------------

    def _today(self) -> str:
        return datetime.fromtimestamp(self._clock()).date().isoformat()

    def question(self) -> OverCap | None:
        """Today's question, if the cap was crossed today."""
        found = self._question
        return found if found is not None and found.day == self._today() else None

    async def answer(self, answer: Answer) -> OverCap | None:
        """Someone answered today's question; None when there is none today (a button
        from another day)."""
        found = self.question()
        if found is None:
            return None
        self._question = replace(found, answer=answer, answered_at=self._clock())
        await self._store.set_meta(ASKED_KEY, json.dumps(self._question.record()))
        return self._question

    async def spent(self, usage: DayUsage) -> None:
        """After a priced call of the live judge: ask once a day when the cap is crossed."""
        cap = self.cap
        if not self.asks or cap is None or usage.usd < cap or self._off is not None:
            return
        if self.question() is not None or self._asking or self._clock() < self._retry_at:
            return
        hard = self.hard_stop if self.hard_stop is not None else cap
        question = OverCap(
            day=self._today(), usd=usage.usd, cap=cap, hard_stop=hard, model=self.model,
            at=self._clock(),
        )  # fmt: skip
        logger.warning(
            "the paid model spent $%.2f today, over max_usd_per_day $%.2f: asking the owner "
            "(it stops by itself at $%.2f)", usage.usd, cap, hard,
        )  # fmt: skip
        ask = self.ask
        if ask is None:  # nobody to ask: said once in the log, the safety stop stays
            self._question = question
            return
        self._asking = True
        task = asyncio.create_task(self._ask(ask, question), name="cloud:ask")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ask(self, ask: Ask, question: OverCap) -> None:
        try:
            await ask(question)
        except Exception as exc:  # never in the way of a verdict; asked again later
            self._retry_at = self._clock() + RETRY_ASK_S
            logger.warning("could not ask about the paid model's spend: %s", exc)
        else:
            self._question = question  # asked: never twice the same day, also after restart
            with contextlib.suppress(Exception):
                await self._store.set_meta(ASKED_KEY, json.dumps(question.record()))
        finally:
            self._asking = False

    async def settled(self) -> None:
        """Wait for a question being sent (tests)."""
        while self._tasks:
            tasks = list(self._tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            self._tasks.difference_update(tasks)


class SwitchedLedger:
    """A ledger that says the paid model is off (`DayUsage.off`, so `check_budget` stops
    the call before anything is sent) and tells the switch what the live judge spent."""

    def __init__(self, inner: UsageLedger, switch: CloudSwitch) -> None:
        self._inner = inner
        self.switch = switch

    async def today(self, backend: str) -> DayUsage:
        usage = await self._inner.today(backend)
        reason = self.switch.off_reason() if is_paid(backend) else None
        return usage if reason is None else replace(usage, off=reason)

    async def add(self, backend: str, *, calls: int, usd: float) -> None:
        await self._inner.add(backend, calls=calls, usd=usd)
        if backend == PAID and usd > 0:
            try:
                await self.switch.spent(await self._inner.today(backend))
            except Exception:  # a question is never worth a lost verdict
                logger.exception("the paid model's spend could not be checked against its cap")


def _json(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
