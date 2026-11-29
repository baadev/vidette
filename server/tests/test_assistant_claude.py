"""Questions answered by Claude (ADR-0044): native tool use through Anthropic's SDK, the cost
in the cloud judge's day, the local model when Claude cannot answer, the /chat switch,
the placeholder, and what names Claude may hear.

Every Anthropic client here is a stub (`Stub`): it records what the SDK would send and
answers from a script. No test opens a connection to Anthropic or needs a real key.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import anthropic
import pytest
from anthropic.types import Message
from fakes.faces import FakeFaceEngine
from fakes.telegram_api import FakeTelegram
from fastapi.testclient import TestClient
from test_assistant import NOW, fake_model
from test_cloud_judge import KEY, PRICES, REQUEST
from test_linked import an_event, clip_at, config
from test_telegram import OWNER, STRANGER_CHAT, TOKEN, Bot, command, make_config, no_sleep

import vidette.telegram.service as service_module
from vidette.api.app import create_app
from vidette.assistant import choice
from vidette.assistant.agent import LAST_ROUND, NOT_RUN, NUDGE, Assistant
from vidette.assistant.claude import LEDGER, anthropic_tools, over_cap
from vidette.assistant.tools import Tools
from vidette.core.config import VidetteConfig, VlmBackend, designed_feature_warnings
from vidette.core.events import InProcessEventBus
from vidette.db import Database
from vidette.runtime import AppRuntime
from vidette.telegram.api import TelegramApi
from vidette.telegram.service import TelegramService
from vidette.vlm.budget import DayUsage, MemoryLedger
from vidette.vlm.endpoint import VlmEndpoint, endpoint_for
from vidette.vlm.softcap import PAID, CloudSwitch, SwitchedLedger

OPEN: list[Database] = []  # closed after each test, also a failed one (else pytest hangs)


@pytest.fixture(autouse=True)
async def _close_databases() -> AsyncIterator[None]:
    yield
    while OPEN:
        await OPEN.pop().close()


# --- the stub SDK ------------------------------------------------------------------------


def says(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def calls(name: str, args: dict[str, Any], call_id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_use", "id": call_id, "name": name, "input": args}


def answer(
    *blocks: dict[str, Any],
    stop: str = "end_turn",
    usage: tuple[int, int, int, int] = (1000, 80, 0, 0),  # in, out, cache read, cache write
) -> Message:
    """A Claude answer as the SDK returns it: a thinking block (empty: `display` omitted),
    then the blocks given."""
    content = [{"type": "thinking", "thinking": "", "signature": "sig"}, *blocks]
    return Message.model_validate(
        {
            "id": "msg_test", "type": "message", "role": "assistant",
            "model": "claude-haiku-5-5", "content": content, "stop_reason": stop,
            "stop_sequence": None,
            "stop_details": (
                {"type": "refusal", "category": "cyber", "explanation": None}
                if stop == "refusal" else None
            ),
            "usage": {
                "input_tokens": usage[0], "output_tokens": usage[1],
                "cache_read_input_tokens": usage[2], "cache_creation_input_tokens": usage[3],
            },
        }
    )  # fmt: skip


class Stub:
    """Plays `anthropic.AsyncAnthropic`: answers `messages.create` from a queue (a
    `BaseException` in it is raised), records each request as it was sent."""

    def __init__(self, *script: Message | BaseException) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.keys: list[str] = []

    @property
    def messages(self) -> Stub:
        return self

    async def create(self, **params: Any) -> Message:
        self.requests.append({**params, "messages": list(params["messages"])})
        if not self.script:
            raise AssertionError("Claude was asked more often than scripted")
        found = self.script.pop(0)
        if isinstance(found, BaseException):
            raise found
        return found

    async def close(self) -> None:
        return None

    def factory(self, _endpoint: VlmEndpoint, key: str) -> Any:
        self.keys.append(key)
        return self


def claude_config(tmp_path: Path, *, backend: str = "cloud", **cloud: Any) -> VidetteConfig:
    cfg = config(tmp_path)
    values: dict[str, Any] = {"preset": "anthropic", "api_key": KEY, "prices": PRICES}
    values.update(cloud)
    return cfg.model_copy(
        update={
            "understanding": cfg.understanding.model_validate(
                {"vlm": {"backend": "local", "cloud": values,
                         "local": {"model": "fake", "base_url": "http://m/v1"}}}
            ),
            "assistant": cfg.assistant.model_copy(update={"backend": backend}),
        }
    )  # fmt: skip


async def setup(tmp_path: Path, **cloud: Any) -> tuple[Database, VidetteConfig, str]:
    cfg = claude_config(tmp_path, **cloud)
    db = Database(cfg.storage.database)
    await db.connect()
    OPEN.append(db)
    own = clip_at(tmp_path / "b", "street", 100)
    other = clip_at(tmp_path / "c", "yard", 110)
    event_id = await an_event(db, own, "street", 100, identity=7)
    await an_event(db, other, "yard", 110, identity=7)
    return db, cfg, event_id


def assistant_for(
    cfg: VidetteConfig,
    db: Database,
    stub: Stub,
    *,
    local: list[dict[str, Any]] | None = None,
    seen: list[dict[str, Any]] | None = None,
    ledger: Any = None,
    names: bool = False,
    switch: CloudSwitch | None = None,
) -> Assistant:
    """The assistant with Claude stubbed and the local model a fake server (`local`: its
    answers; none means any call to it fails the test)."""
    return Assistant(
        cfg, Tools(cfg, db, names=names, clock=lambda: NOW),
        ledger=ledger if ledger is not None else MemoryLedger(),
        http=fake_model(local or [], seen if seen is not None else []), clock=lambda: NOW,
        sdk=stub.factory, store=db, switch=switch,
    )  # fmt: skip


# --- the conversation --------------------------------------------------------------------


async def test_claude_calls_a_tool_natively_then_answers(tmp_path: Path) -> None:
    db, cfg, event_id = await setup(tmp_path)
    stub = Stub(
        answer(calls("clips_at", {"time": "current"}), stop="tool_use"),
        answer(says("Во дворе в это же время был тот же человек.")),
    )
    local: list[dict[str, Any]] = []
    assistant = assistant_for(cfg, db, stub, seen=local)
    reply = await assistant.answer("Что видели остальные?", event_id=event_id)
    assert reply.text == "Во дворе в это же время был тот же человек."
    assert reply.model_calls == 2 and reply.by == "cloud" and local == []
    assert stub.keys == [KEY], "one client for the key in force"
    first, second = stub.requests
    assert (first["model"], first["max_tokens"]) == ("claude-haiku-5-5", 2048)
    assert first["output_config"] == {"effort": "low"} and "temperature" not in first
    tools = {tool["name"]: tool for tool in first["tools"]}
    assert tools["clips_at"]["input_schema"]["required"] == ["time"]
    assert "parameters" not in tools["clips_at"] and "type" not in tools["clips_at"]
    assert second["tools"] == first["tools"], "the same tools every round: the cache holds"
    stable, volatile = first["system"]
    assert stable["cache_control"] == {"type": "ephemeral"}
    assert "It is now" not in stable["text"] and "Cameras: door (door)" in stable["text"]
    assert "It is now 2026-11-14 13:00" in volatile["text"]
    assert "event_id current" in volatile["text"] and "cache_control" not in volatile
    assert second["system"] == first["system"]
    question, turn, results = second["messages"]
    assert question == {"role": "user", "content": "Что видели остальные?"}
    assert turn["role"] == "assistant"
    assert [block.type for block in turn["content"]] == ["thinking", "tool_use"], "as it came"
    [result] = results["content"]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1"
    assert "same_person_by_face" in result["content"] and "is_error" not in result
    await db.close()


async def test_every_call_gets_a_result_and_the_last_round_must_answer(tmp_path: Path) -> None:
    db, cfg, _event = await setup(tmp_path)
    cfg = cfg.model_copy(update={"assistant": cfg.assistant.model_copy(update={"max_steps": 1})})
    three = (
        calls("find_events", {"since": "-3h"}, "t1"), calls("today", {}, "t2"),
        calls("find_events", {"since": "-1h"}, "t3"),
    )  # fmt: skip
    stub = Stub(
        answer(*three, stop="tool_use"),
        answer(says("Два события, оба прохожие."), calls("today", {}, "t4"), stop="tool_use"),
    )
    reply = await assistant_for(cfg, db, stub).answer("Что было за последние три часа?")
    assert reply.text == "Два события, оба прохожие.", "the last round's words, no more tools"
    results = stub.requests[1]["messages"][-1]["content"]
    assert [r.get("tool_use_id") for r in results[:3]] == ["t1", "t2", "t3"]
    assert results[2] == {"type": "tool_result", "tool_use_id": "t3", "content": NOT_RUN,
                          "is_error": True}  # fmt: skip
    assert "is_error" in results[1], "today without a digest says why, as an error"
    assert results[3] == {"type": "text", "text": LAST_ROUND}
    await db.close()


async def test_an_answer_of_only_thinking_is_asked_for_in_words(tmp_path: Path) -> None:
    db, cfg, _event = await setup(tmp_path)
    stub = Stub(answer(), answer(says("Ничего не было.")))
    reply = await assistant_for(cfg, db, stub).answer("Что было ночью?")
    assert reply.text == "Ничего не было." and reply.model_calls == 2
    assert stub.requests[1]["messages"][1:] == [{"role": "user", "content": NUDGE}]
    await db.close()


def test_tool_specs_become_anthropic_tools() -> None:
    spec = {"name": "x", "description": "d", "parameters": {"type": "object", "properties": {}}}
    assert anthropic_tools([spec]) == [
        {"name": "x", "description": "d", "input_schema": {"type": "object", "properties": {}}}
    ]


# --- the cost, the shared budget, the fallback -------------------------------------------


async def test_the_cost_counts_in_the_cloud_judges_day(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db, cfg, _event = await setup(tmp_path)
    ledger = MemoryLedger()
    stub = Stub(answer(says("Тихо."), usage=(1000, 100, 2000, 0)))
    caplog.set_level(logging.INFO, logger="vidette.assistant.claude")
    await assistant_for(cfg, db, stub, ledger=ledger).answer("Секретный вопрос про калитку?")
    usd = 1000 * 0.10 / 1e6 + 2000 * 0.01 / 1e6 + 100 * 0.50 / 1e6
    paid = await ledger.today(PAID)
    assert paid.usd == pytest.approx(usd) and paid.calls == 0, "the judge's calls are its own"
    assert (await ledger.today(LEDGER)).calls == 1
    [line] = [r.getMessage() for r in caplog.records if r.name == "vidette.assistant.claude"]
    assert "3000 tokens in (2000 from cache, 0 to cache), 100 out, $0.00017" in line
    assert "калитк" not in line and KEY not in line, "no question, no key in the log"
    await db.close()


async def test_chat_spend_past_the_cap_asks_the_owner_like_the_judges(tmp_path: Path) -> None:
    db, cfg, _event = await setup(tmp_path, max_usd_per_day=0.0001)
    switch = CloudSwitch(db, model="claude-haiku-5-5", cap=0.0001, hard_stop=0.0003, asks=True)
    asked: list[Any] = []

    async def ask(question: Any) -> None:
        asked.append(question)

    switch.ask = ask
    ledger = SwitchedLedger(MemoryLedger(), switch)
    stub = Stub(answer(says("Тихо."), usage=(1000, 100, 2000, 0)))
    await assistant_for(cfg, db, stub, ledger=ledger, switch=switch).answer("Что было?")
    await switch.settled()
    assert len(asked) == 1 and asked[0].usd >= 0.0001
    await db.close()


def test_the_cap_for_a_chat_question(tmp_path: Path) -> None:
    endpoint = endpoint_for(claude_config(tmp_path, max_usd_per_day=2), VlmBackend.cloud)
    assert over_cap(endpoint, DayUsage(usd=1.99), go_on=False) is None
    assert "reached $2.00" in str(over_cap(endpoint, DayUsage(usd=2.0), go_on=False))
    # on_budget: ask: the owner's cap stops chat; their «go on» lets it run to the safety stop
    asking = dataclasses.replace(endpoint, max_usd_per_day=6.0, ask_usd_per_day=2.0)
    assert over_cap(asking, DayUsage(usd=2.5), go_on=False) is not None
    assert over_cap(asking, DayUsage(usd=2.5), go_on=True) is None
    assert "reached $6.00" in str(over_cap(asking, DayUsage(usd=6.0), go_on=True))


async def test_over_the_cap_or_switched_off_the_local_model_answers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db, cfg, _event = await setup(tmp_path, max_usd_per_day=2)
    ledger = MemoryLedger()
    await ledger.add(PAID, calls=40, usd=2.5)  # the judge spent the day's money
    stub = Stub()  # any call to Claude fails the test
    caplog.set_level(logging.INFO, logger="vidette.assistant.agent")
    local = [{"role": "assistant", "content": "Два события, оба прохожие."}]
    reply = await assistant_for(cfg, db, stub, ledger=ledger, local=local).answer("Что было?")
    assert reply.text == "Два события, оба прохожие." and reply.by == "local"
    assert stub.requests == [] and stub.keys == []
    said = [r for r in caplog.records if "the local model answers instead" in r.getMessage()]
    assert said and said[0].levelno == logging.INFO and "reached $2.00" in said[0].getMessage()

    switch = CloudSwitch(db)
    await switch.switch_off("test")
    switched = SwitchedLedger(MemoryLedger(), switch)
    assistant = assistant_for(cfg, db, stub, ledger=switched, local=local, switch=switch)
    reply = await assistant.answer("Что было?")
    assert reply.by == "local" and stub.requests == []
    problem = await assistant.cloud_problem()
    assert problem is not None and problem.kind == "off"
    await db.close()


async def test_a_network_error_or_no_key_and_the_local_model_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, cfg, _event = await setup(tmp_path)
    local = [{"role": "assistant", "content": "Локально: тихо."}]
    # the network fails after a tool ran: the local model answers the question anew
    stub = Stub(
        answer(calls("find_events", {"since": "-3h"}), stop="tool_use"),
        anthropic.APIConnectionError(request=REQUEST),
    )
    seen: list[dict[str, Any]] = []
    reply = await assistant_for(cfg, db, stub, local=local, seen=seen).answer("Что было?")
    assert reply.text == "Локально: тихо." and reply.by == "local" and len(seen) == 1
    assert seen[0]["messages"][-1] == {"role": "user", "content": "Что было?"}
    # a refusal by the vendor's safety system: the same
    refused = Stub(answer(says(""), stop="refusal"))
    reply = await assistant_for(cfg, db, refused, local=local).answer("Что было?")
    assert reply.by == "local"
    # no key anywhere: nothing is sent, nothing counted
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    keyless = claude_config(tmp_path, api_key=None, api_key_file=str(tmp_path / "none.key"))
    ledger = MemoryLedger()
    nobody = Stub()
    reply = await assistant_for(keyless, db, nobody, local=local, ledger=ledger).answer("Что?")
    assert reply.by == "local" and nobody.keys == [] and (await ledger.today(LEDGER)).calls == 0
    # and the local model down too: the error reply as before
    failing = Stub(anthropic.APIConnectionError(request=REQUEST))
    down = assistant_for(cfg, db, failing, local=[{"status": 500, "text": "boom"}])
    reply = await down.answer("Что было?")
    assert "HTTP 500" in reply.text and reply.by is None
    await db.close()


# --- what Claude may hear ----------------------------------------------------------------


@pytest.mark.parametrize("share", [False, True])
async def test_names_go_to_claude_only_with_share_identities(tmp_path: Path, share: bool) -> None:
    db, cfg, _event = await setup(tmp_path, share_identities=share)
    own = clip_at(tmp_path / "a", "door", 300)
    event_id = await an_event(db, own, "door", 300)
    row = await db.get_event(event_id)
    assert row is not None and row.intent is not None
    row.intent["people"]["seen"] = [
        {"n": 1, "status": "known", "person": "sam", "name": "Sam", "score": 0.7},
        {"n": 2, "status": "unknown", "score": 0.2, "identity": {"id": 3, "name": "Соседка",
                                                                  "status": "familiar"}},
    ]  # fmt: skip
    await db.update_event(event_id, intent=row.intent)
    stub = Stub(
        answer(calls("event_detail", {"event_id": "current"}), stop="tool_use"),
        anthropic.APIConnectionError(request=REQUEST),
    )
    seen: list[dict[str, Any]] = []
    local = [{"role": "assistant", "content": "Свой и знакомая."}]
    assistant = assistant_for(cfg, db, stub, names=True, local=local, seen=seen)
    await assistant.answer("Кто там был?", event_id=event_id)
    to_claude = json.dumps(stub.requests, ensure_ascii=False, default=str)
    assert "event_detail" in to_claude and len(stub.requests) == 2, "the tool's result went too"
    assert ("Sam" in to_claude) is share, "the enrolled household only with share_identities"
    assert "Соседка" not in to_claude, "a name given to an identity never goes"
    assert "one of us" in to_claude and "familiar #3" in to_claude
    assert "Sam" in json.dumps(seen, ensure_ascii=False), "the local model hears what it may"
    await db.close()


def test_the_validator_accepts_claude_for_questions(tmp_path: Path) -> None:
    data: dict[str, Any] = {
        "understanding": {"vlm": {"cloud": {"preset": "anthropic"}}},
        "assistant": {"backend": "cloud"},
    }
    assert VidetteConfig.model_validate(data).assistant.backend == "cloud"
    base = make_config(tmp_path)
    for share, said in ((False, "never a name"), (True, "the enrolled household's names")):
        cloud = {"preset": "anthropic", "share_identities": share}
        cfg = base.model_copy(update={
            "understanding": base.understanding.model_validate({"vlm": {"cloud": cloud}}),
            "assistant": base.assistant.model_copy(update={"backend": "cloud"}),
        })  # fmt: skip
        [line] = [w for w in designed_feature_warnings(cfg) if w.startswith("assistant.backend")]
        assert said in line and "Anthropic" in line


# --- the choice: stored, honoured, in the bot and the API --------------------------------


async def test_the_choice_is_stored_and_honoured_after_a_restart(tmp_path: Path) -> None:
    db, cfg, _event = await setup(tmp_path)
    local_first = cfg.assistant.model_copy(update={"backend": "local"})
    cfg = cfg.model_copy(update={"assistant": local_first})
    first = assistant_for(cfg, db, Stub())
    assert await first.backend() == "local"
    await first.choose("cloud")
    assert await db.get_meta(choice.CHOICE_KEY) == "cloud"
    stub = Stub(answer(says("Тихо.")))
    restarted = assistant_for(cfg, db, stub)
    reply = await restarted.answer("Что было?")
    assert reply.by == "cloud" and len(stub.requests) == 1
    await restarted.choose("local")
    local = [{"role": "assistant", "content": "Локально."}]
    assert (await assistant_for(cfg, db, Stub(), local=local).answer("Что?")).by == "local"
    # a stored cloud without a cloud section, or questions off in the config: the config
    plain = config(tmp_path)
    assert choice.effective(plain, "cloud") == "local"
    off = plain.model_copy(update={"assistant": plain.assistant.model_copy(update={"backend":
                                                                                   "none"})})
    assert choice.effective(off, "cloud") == "none"
    await db.close()


async def claude_bot(tmp_path: Path, **cloud: Any) -> Bot:
    base = make_config(tmp_path)
    values: dict[str, Any] = {"preset": "anthropic", "api_key": KEY, "prices": PRICES}
    values.update(cloud)
    vlm = base.understanding.vlm.model_dump()
    vlm["cloud"] = values
    cfg = base.model_copy(update={"understanding": base.understanding.model_validate(
        {**base.understanding.model_dump(), "vlm": vlm})})  # fmt: skip
    clock = [NOW]
    db = Database(cfg.storage.database, clock=lambda: clock[0])
    await db.connect()
    OPEN.append(db)
    fake = FakeTelegram()
    api = TelegramApi(TOKEN, base_url="http://telegram.test", transport=fake.transport(),
                      sleep=no_sleep)  # fmt: skip
    service = TelegramService(
        cfg, db, InProcessEventBus(), emit=_noop, api=api, face_engine=FakeFaceEngine(),
        clock=lambda: clock[0], sleep=no_sleep, cloud=CloudSwitch(db),
    )  # fmt: skip
    return Bot(service, fake, db, cfg, tmp_path / "front-door", clock)


async def _noop(_kind: str, _payload: dict[str, Any]) -> None:
    return None


def press(data: str, message_id: int, *, chat: int = OWNER) -> dict[str, Any]:
    return {
        "update_id": 9,
        "callback_query": {
            "id": "cb9", "from": {"id": chat}, "data": data,
            "message": {"message_id": message_id, "chat": {"id": chat}},
        },
    }  # fmt: skip


def question(b: Bot, text: str) -> dict[str, Any]:
    return {"update_id": 11, "message": {"message_id": 78, "date": int(b.clock[0]),
                                         "chat": {"id": OWNER}, "text": text}}  # fmt: skip


async def test_chat_shows_who_answers_and_a_tap_switches(tmp_path: Path) -> None:
    b = await claude_bot(tmp_path)
    try:
        assistant = b.service._assistant
        assert assistant is not None
        stub = Stub(answer(says("Тихо, никого.")))
        assistant._sdk = stub.factory
        await b.service.handle_update(command("/chat"))
        sent = b.fake.last("sendMessage").params
        assert sent["text"].startswith("💬 На вопросы отвечает локальная модель (fake-vlm)")
        [row] = sent["reply_markup"]["inline_keyboard"]
        assert [(x["text"], x["callback_data"]) for x in row] == [
            ("Claude", "ch:cloud"), ("✓ Локальная", "ch:local")
        ]
        await b.service.handle_update(press("ch:cloud", 60, chat=STRANGER_CHAT))
        assert await b.db.get_meta(choice.CHOICE_KEY) is None, "strangers change nothing"
        await b.service.handle_update(press("ch:cloud", 60))
        assert await b.db.get_meta(choice.CHOICE_KEY) == "cloud"
        edited = b.fake.last("editMessageText").params
        assert edited["text"].startswith(
            "Готово: теперь отвечает Claude.\n💬 На вопросы отвечает Claude (claude-haiku-5-5)"
        )
        assert "без имён, лиц и кадров" in edited["text"]
        assert "✓ Claude" in json.dumps(edited["reply_markup"], ensure_ascii=False)
        toast = b.fake.last("answerCallbackQuery").params["text"]
        assert toast == "Готово: теперь отвечает Claude."

        await b.service.handle_update(question(b, "Что было ночью?"))
        await asyncio.gather(*b.service._work)
        assert b.fake.last("sendMessage").params["text"] == "Тихо, никого."
        assert len(stub.requests) == 1
        row = await b.db.telegram_message_at(OWNER, b.fake.next_id)
        assert row is not None and row.kind == "answer" and row.data.get("by") == "cloud"

        # switched off: /chat says the local model answers for now
        assert b.service.cloud is not None
        await b.service.cloud.switch_off("test")
        await b.service.handle_update(command("/чат"))
        text = b.fake.last("sendMessage").params["text"]
        assert "Сейчас Claude не спрашиваю (платная модель выключена)" in text
    finally:
        await b.service.api.aclose()
        await b.db.close()


@pytest.mark.parametrize(
    ("backend", "wait"),
    [("cloud", "⏳ Смотрю записи…"),
     ("local", "⏳ Смотрю записи, локальная модель отвечает до пары минут…")],
)  # fmt: skip
async def test_the_placeholder_says_who_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, wait: str
) -> None:
    monkeypatch.setattr(service_module, "WAIT_SAY_S", 0.0)
    b = await claude_bot(tmp_path)
    try:
        assistant = b.service._assistant
        assert assistant is not None
        await assistant.choose(choice.parse(backend) or "local")
        assistant._sdk = Stub(answer(says("Тихо."))).factory
        assistant._http = fake_model([{"role": "assistant", "content": "Тихо."}], [])
        await b.service.handle_update(question(b, "Что было ночью?"))
        await asyncio.gather(*b.service._work)
        texts = [c.params["text"] for c in b.fake.all("sendMessage")]
        assert texts == [wait, "Тихо."]
    finally:
        await b.service.api.aclose()
        await b.db.close()


@pytest.fixture
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("VIDETTE_WEB_DIST", str(tmp_path / "no-web-dist"))
    cfg = VidetteConfig.model_validate({
        "server": {"auth": {"mode": "none"}},
        "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
        "understanding": {"vlm": {"cloud": {"preset": "anthropic", "share_identities": True}}},
    })  # fmt: skip
    with TestClient(create_app(AppRuntime(cfg), workers=False)) as client:
        yield client


def test_the_api_reads_and_stores_the_choice(api_client: TestClient) -> None:
    got = api_client.get("/api/v1/settings/assistant").json()
    assert got["backend"] == "local" and got["source"] == "config"
    options = {o["id"]: o for o in got["options"]}
    assert options["cloud"]["label"] == "Claude" and options["cloud"]["available"] is True
    assert "enrolled household's names" in options["cloud"]["privacy"]
    stored = api_client.put("/api/v1/settings/assistant", json={"backend": "cloud"}).json()
    assert stored["backend"] == "cloud" and stored["source"] == "ui"
    kinds = [e["kind"] for e in api_client.get("/api/v1/system/events").json()]
    assert "assistant.backend_changed" in kinds
    bad = api_client.put("/api/v1/settings/assistant", json={"backend": "none"})
    assert bad.status_code == 422
