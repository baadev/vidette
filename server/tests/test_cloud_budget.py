"""The paid model's daily cap as a question (ADR-0028): `on_budget: stop | ask`, the one
question a day, the safety stop, and the off switch that sends every clip to the local
model until it is switched on again.

No test talks to Anthropic or Telegram: the Claude client gets a stub SDK, the bot a fake
Bot API. No key is read.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fakes.telegram_api import TOKEN, FakeTelegram
from test_cloud_judge import PRICES, SAMPLE, StubAnthropic, ask, claude_client

from vidette.core.config import (
    ASK_HARD_STOP_TIMES,
    VidetteConfig,
    VlmBackend,
    designed_feature_warnings,
)
from vidette.core.events import InProcessEventBus
from vidette.db import Database
from vidette.eval.dataset import load_dataset
from vidette.runtime import AppRuntime
from vidette.telegram.api import TelegramApi
from vidette.telegram.service import TelegramService, unjudged_reason
from vidette.verdicts.base import PolicyText
from vidette.verdicts.vlm import VlmJudge
from vidette.vlm.budget import DayUsage, MemoryLedger
from vidette.vlm.client import VlmError, check_budget
from vidette.vlm.endpoint import endpoint_for
from vidette.vlm.softcap import (
    ASKED_KEY,
    OFF_KEY,
    RETRY_ASK_S,
    CloudSwitch,
    OverCap,
    SwitchedLedger,
)

OWNER, MEMBER, STRANGER_CHAT = 1001, 1002, 9999
ALERTS = 11


def config(tmp_path: Path | None = None, *, telegram: bool = True, **cloud: Any) -> VidetteConfig:
    values: dict[str, Any] = {
        "preset": "anthropic", "prices": PRICES, "max_usd_per_day": 2.0, "on_budget": "ask",
    }  # fmt: skip
    values.update(cloud)
    data: dict[str, Any] = {"understanding": {"vlm": {"backend": "local", "cloud": values}}}
    if tmp_path is not None:
        data["storage"] = {
            "media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db"),
        }  # fmt: skip
    if telegram:
        data["notifications"] = {
            "telegram": {
                "token": TOKEN, "allowed_chats": f"{OWNER},{MEMBER}",
                "topics": f"{OWNER}:alerts={ALERTS},digest=12", "language": "ru",
                "api_url": "http://telegram.test",
            }
        }  # fmt: skip
    return VidetteConfig.model_validate(data)


class Meta:
    """The database's meta table, in memory."""

    def __init__(self) -> None:
        self.rows: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.rows.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.rows[key] = value


class Asked:
    def __init__(self, fail: int = 0) -> None:
        self.questions: list[OverCap] = []
        self.fail = fail

    async def __call__(self, question: OverCap) -> None:
        if self.fail:
            self.fail -= 1
            raise RuntimeError("Telegram is down")
        self.questions.append(question)


def switch_for(meta: Meta, clock: list[float], *, asks: bool = True) -> CloudSwitch:
    return CloudSwitch(
        meta, model="claude-haiku-5-5", cap=2.0, hard_stop=2.0 * ASK_HARD_STOP_TIMES,
        asks=asks, clock=lambda: clock[0],
    )  # fmt: skip


# --- config ----------------------------------------------------------------------------


def test_stop_is_the_default_and_ask_needs_a_cap_and_a_bot_to_ask() -> None:
    stop = config(on_budget="stop")
    assert VidetteConfig.model_validate(
        {"understanding": {"vlm": {"cloud": {"preset": "anthropic"}}}}
    ).understanding.vlm.cloud.on_budget == "stop"  # type: ignore[union-attr]
    endpoint = endpoint_for(stop, VlmBackend.cloud)
    assert (endpoint.max_usd_per_day, endpoint.ask_usd_per_day) == (2.0, None)

    asks = config()
    assert asks.asks_over_budget
    endpoint = endpoint_for(asks, VlmBackend.cloud)
    assert endpoint.ask_usd_per_day == 2.0
    assert endpoint.max_usd_per_day == 2.0 * ASK_HARD_STOP_TIMES == 6.0, "the safety stop"
    assert not any("on_budget" in w for w in designed_feature_warnings(asks))

    with pytest.raises(ValueError, match="max_usd_per_day is not set"):
        config(max_usd_per_day=None)

    nobody = config(telegram=False)
    assert not nobody.asks_over_budget, "nobody to ask: it stops at the cap"
    assert endpoint_for(nobody, VlmBackend.cloud).max_usd_per_day == 2.0
    assert any("on_budget: ask needs the Telegram bot" in w
               for w in designed_feature_warnings(nobody))  # fmt: skip


def test_the_off_switch_and_the_safety_stop_stop_a_call_before_it_is_sent() -> None:
    asks = endpoint_for(config(), VlmBackend.cloud)
    check_budget(asks, DayUsage(calls=10, usd=2.5))  # over the cap: it goes on
    with pytest.raises(VlmError, match="safety stop") as found:
        check_budget(asks, DayUsage(calls=10, usd=6.0))
    assert found.value.kind == "budget" and not found.value.sent
    stops = endpoint_for(config(on_budget="stop"), VlmBackend.cloud)
    with pytest.raises(VlmError, match="daily VLM spend reached \\("):
        check_budget(stops, DayUsage(calls=10, usd=2.0))
    with pytest.raises(VlmError, match="switched off") as found:
        check_budget(asks, DayUsage(off="switched off by the owner at 21:40"))
    assert found.value.kind == "off" and not found.value.sent


# --- the switch and the question ---------------------------------------------------------


async def test_crossing_the_cap_asks_once_a_day_also_after_a_restart() -> None:
    meta, clock = Meta(), [time.time()]
    switch = switch_for(meta, clock)
    asked = Asked()
    switch.ask = asked
    ledger = SwitchedLedger(MemoryLedger(clock=lambda: clock[0]), switch)

    await ledger.add("cloud", calls=1, usd=1.5)
    await switch.settled()
    assert asked.questions == [], "under the cap: nothing to ask"
    await ledger.add("cloud", calls=1, usd=0.6)
    await switch.settled()
    [question] = asked.questions
    assert (question.usd, question.cap, question.hard_stop) == (pytest.approx(2.1), 2.0, 6.0)
    await ledger.add("cloud", calls=1, usd=0.5)
    await ledger.add("deep-cloud", calls=1, usd=9.0)  # deep counts apart: never asks
    await ledger.add("local", calls=1, usd=0.0)
    await switch.settled()
    assert len(asked.questions) == 1, "one question a day"

    restarted = switch_for(meta, clock)
    await restarted.load()
    restarted.ask = asked
    await SwitchedLedger(MemoryLedger(clock=lambda: clock[0]), restarted).add(
        "cloud", calls=1, usd=3.0
    )
    await restarted.settled()
    assert len(asked.questions) == 1, "asked today already, also after a restart"
    assert ASKED_KEY in meta.rows

    clock[0] += 86400  # tomorrow
    tomorrow = SwitchedLedger(MemoryLedger(clock=lambda: clock[0]), restarted)
    await tomorrow.add("cloud", calls=1, usd=2.0)
    await restarted.settled()
    assert len(asked.questions) == 2


async def test_a_question_telegram_did_not_take_goes_again_later() -> None:
    meta, clock = Meta(), [time.time()]
    switch = switch_for(meta, clock)
    asked = Asked(fail=1)
    switch.ask = asked
    ledger = SwitchedLedger(MemoryLedger(clock=lambda: clock[0]), switch)
    await ledger.add("cloud", calls=1, usd=2.2)
    await switch.settled()
    assert asked.questions == [] and switch.question() is None
    await ledger.add("cloud", calls=1, usd=0.1)
    await switch.settled()
    assert asked.questions == [], "not before the pause"
    clock[0] += RETRY_ASK_S + 1
    await ledger.add("cloud", calls=1, usd=0.1)
    await switch.settled()
    assert len(asked.questions) == 1


async def test_off_stops_every_paid_call_until_switched_on_and_survives_a_restart() -> None:
    meta, clock = Meta(), [time.time()]
    switch = switch_for(meta, clock)
    ledger = SwitchedLedger(MemoryLedger(clock=lambda: clock[0]), switch)
    await switch.switch_off("telegram")
    assert (await ledger.today("cloud")).off is not None
    assert (await ledger.today("deep-cloud")).off is not None, "every paid call"
    assert (await ledger.today("local")).off is None, "the local model is never off"

    stub = StubAnthropic()
    client = claude_client(stub, endpoint_for(config(), VlmBackend.cloud), ledger)
    with pytest.raises(VlmError) as found:
        await ask(client)
    assert found.value.kind == "off" and stub.requests == [], "nothing leaves the house"

    restarted = switch_for(meta, clock)
    await restarted.load()
    assert restarted.off is not None and OFF_KEY in meta.rows
    await restarted.switch_on("telegram")
    again = switch_for(meta, clock)
    await again.load()
    assert again.off is None


async def test_a_switched_off_cloud_judge_gives_no_answer_so_the_local_one_judges() -> None:
    """The router's contract (ADR-0026): a verdict with `error` is a cloud that did not
    answer, and the local model judges the clip instead."""
    meta, clock = Meta(), [time.time()]
    switch = switch_for(meta, clock)
    await switch.switch_off("telegram")
    ledger = SwitchedLedger(MemoryLedger(), switch)
    stub = StubAnthropic()
    judge = VlmJudge(client=claude_client(stub, endpoint_for(config(), VlmBackend.cloud), ledger))
    dataset = load_dataset(SAMPLE)
    case = dataset.case(dataset.labels.entries[0])
    verdict = await judge.judge(case, PolicyText("p", "d"))
    assert verdict.error == "off" and verdict.abstained and stub.requests == []
    assert unjudged_reason(f"no verdict: {verdict.rationale}") == "платная модель выключена"


async def test_the_system_page_choice_of_the_cloud_judges_locally_while_off(
    tmp_path: Path,
) -> None:
    runtime = AppRuntime(config(tmp_path))
    await runtime.db.connect()
    await runtime.cloud_switch.load()
    from vidette.vlm.endpoint import BACKEND_META_KEY

    await runtime.db.set_meta(BACKEND_META_KEY, "cloud")
    assert await runtime.vlm_backend() is VlmBackend.cloud
    await runtime.cloud_switch.switch_off("telegram")
    assert await runtime.vlm_backend() is VlmBackend.local
    assert "выключена с" in await runtime._paid_line()
    await runtime.cloud_switch.switch_on("telegram")
    assert await runtime.vlm_backend() is VlmBackend.cloud
    assert await runtime._paid_line() == ""
    await runtime.db.close()


# --- the bot -------------------------------------------------------------------------------


async def bot(tmp_path: Path) -> tuple[TelegramService, FakeTelegram, CloudSwitch, Database]:
    cfg = config(tmp_path)
    db = Database(cfg.storage.database)
    await db.connect()
    fake = FakeTelegram()

    async def no_sleep(_s: float) -> None:
        return None

    async def noop(_kind: str, _payload: dict[str, Any]) -> None:
        return None

    api = TelegramApi(TOKEN, base_url="http://telegram.test", transport=fake.transport(),
                      sleep=no_sleep)  # fmt: skip
    switch = CloudSwitch(db, model="claude-haiku-5-5", cap=2.0, hard_stop=6.0, asks=True)
    await switch.load()
    service = TelegramService(
        cfg, db, InProcessEventBus(), emit=noop, api=api, sleep=no_sleep, cloud=switch,
    )  # fmt: skip
    return service, fake, switch, db


def press(data: str, message_id: int, *, chat: int = OWNER, n: int = 1) -> dict[str, Any]:
    return {
        "update_id": n,
        "callback_query": {
            "id": f"cb{n}", "from": {"id": chat}, "data": data,
            "message": {"message_id": message_id, "chat": {"id": chat}},
        },
    }  # fmt: skip


def buttons(params: dict[str, Any]) -> list[tuple[str, str]]:
    markup = params.get("reply_markup") or {}
    return [(b["text"], b["callback_data"]) for row in markup["inline_keyboard"] for b in row]


async def test_the_bot_asks_the_owner_once_and_the_buttons_switch_the_paid_model(
    tmp_path: Path,
) -> None:
    service, fake, switch, db = await bot(tmp_path)
    assert switch.ask == service.ask_over_cap, "the bot is the one who asks"
    ledger = SwitchedLedger(MemoryLedger(), switch)
    await ledger.add("cloud", calls=1, usd=2.04)
    await switch.settled()
    [sent] = fake.all("sendMessage")
    question = sent.params
    assert question["chat_id"] == OWNER and question["message_thread_id"] == ALERTS
    assert "потратила сегодня $2.04, больше порога $2.00" in question["text"]
    assert "на $6.00 остановится сама" in question["text"]
    assert buttons(question) == [
        ("Продолжать", "b:go"), ("Выключить платную модель", "b:off"),
    ]  # fmt: skip
    message_id = fake.next_id

    await service.handle_update(press("b:off", message_id, chat=STRANGER_CHAT))
    assert switch.off is None, "strangers press nothing"

    await service.handle_update(press("b:off", message_id))
    assert switch.off is not None and (await ledger.today("cloud")).off is not None
    edited = fake.last("editMessageText").params
    assert edited["text"].startswith("⏸ Платная модель выключена")
    assert buttons(edited) == [("Включить снова", "b:on")]
    assert fake.last("answerCallbackQuery").params["text"] == "Платная модель выключена"

    await service.handle_update({"update_id": 3, "message": {
        "message_id": 50, "date": int(time.time()), "text": "/status", "chat": {"id": OWNER},
    }})  # fmt: skip
    notice = fake.all("sendMessage")[2].params  # the question, /status, then this
    assert notice["text"].startswith("⏸ Платная модель выключена с ")
    assert buttons(notice) == [("Включить снова", "b:on")]

    await service.handle_update(press("b:on", message_id, n=4))
    assert switch.off is None
    assert fake.last("editMessageText").params["text"] == "▶️ Платная модель снова включена."

    await service.handle_update(press("b:go", message_id, n=5))
    assert switch.question() is not None and switch.question().answer == "continue"  # type: ignore[union-attr]
    went = fake.last("editMessageText").params
    assert went["text"].endswith("Сегодня больше не спрошу.") and "$2.04" in went["text"]
    assert went.get("reply_markup") is None
    await db.close()
