"""Questions in plain words (ADR-0017): the tools, the quick answers, the tool-calling loop
against a fake OpenAI-compatible server (native tool calls and the JSON-action fallback),
privacy for a cloud model, the bot's conversation, and the MCP endpoint."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_linked import T0, an_event, clip_at, config

import vidette.assistant.tools as tools_module
import vidette.auth.deps as auth_deps
from vidette.api.routers.mcp import router as mcp_router
from vidette.assistant.agent import Assistant, can_do, fit_tool_results
from vidette.assistant.tools import ToolError, Tools, parse_when
from vidette.auth.service import ANONYMOUS_ADMIN, Principal
from vidette.db import Database
from vidette.linked import Original
from vidette.telegram.i18n import t
from vidette.vlm.budget import MemoryLedger

NOW = T0.timestamp() + 3600


def model_config(tmp_path: Path, backend: str = "local") -> Any:
    cfg = config(tmp_path)
    return cfg.model_copy(
        update={
            "understanding": cfg.understanding.model_validate(
                {"vlm": {"backend": "local", "local": {"model": "fake", "base_url": "http://m/v1"},
                         "cloud": {"preset": "openai", "model": "fake", "api_key": "k"}}}
            ),
            "assistant": cfg.assistant.model_copy(update={"backend": backend}),
        }
    )  # fmt: skip


async def setup(tmp_path: Path) -> tuple[Database, Any, str]:
    cfg = model_config(tmp_path)
    db = Database(cfg.storage.database)
    await db.connect()
    own = clip_at(tmp_path / "b", "street", 100)
    other = clip_at(tmp_path / "c", "yard", 110)
    event_id = await an_event(db, own, "street", 100, identity=7)
    await an_event(db, other, "yard", 110, identity=7)
    return db, cfg, event_id


def test_times_in_plain_words() -> None:
    now = T0.timestamp()
    assert parse_when("12:00", now=now + 60) == now
    assert parse_when("-2h", now=now) == now - 7200
    assert parse_when("2026-11-14 12:00", now=now + 86400) == now
    try:
        parse_when("вчера вечером", now=now)
    except ToolError as exc:
        assert "HH:MM" in str(exc)
    else:
        raise AssertionError("an unreadable time is said plainly")


async def test_the_tools_find_events_clips_and_faces(tmp_path: Path) -> None:
    db, cfg, event_id = await setup(tmp_path)
    tools = Tools(cfg, db, camera_name=str.upper, clock=lambda: NOW)
    found = (await tools.call("find_events", {"since": "-3h"})).data
    assert found["total"] == 2 and found["events"][0]["cam"] == "YARD"
    assert found["events"][0]["faces"] == ["stranger #7"]
    by_face = (await tools.call("find_events", {"since": "-3h", "identity": 7})).data
    assert by_face["total"] == 2
    tools.current = event_id
    detail = (await tools.call("event_detail", {"event_id": "current"})).data
    assert detail["id"] == event_id and detail["what"] == "passer_by"
    around = (await tools.call("clips_at", {"time": "current"})).data
    yard = next(c for c in around["clips"] if c["cam"] == "YARD")
    assert yard["same_person_by_face"] is True
    assert around["nothing_from"] == ["DOOR"], "the camera that slept is named"
    try:
        await tools.call("mark_event", {"event_id": event_id, "answer": "right"})
    except ToolError as exc:
        assert "только из чата" in str(exc)
    await db.close()


def fake_model(answers: list[dict[str, Any]], seen: list[dict[str, Any]]) -> httpx.AsyncClient:
    queue = list(answers)

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        reply = queue.pop(0)
        if "status" in reply:
            return httpx.Response(reply["status"], text=reply["text"])
        return httpx.Response(200, json={"choices": [{"message": reply}]})

    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


async def test_the_model_calls_tools_then_answers_briefly(tmp_path: Path) -> None:
    db, cfg, event_id = await setup(tmp_path)
    seen: list[dict[str, Any]] = []
    call = {"id": "c1", "type": "function",
            "function": {"name": "clips_at",
                         "arguments": json.dumps({"time": "current"})}}  # fmt: skip
    http = fake_model(
        [{"role": "assistant", "content": "", "tool_calls": [call]},
         {"role": "assistant", "content": "Во дворе в это же время был тот же человек."}],
        seen,
    )  # fmt: skip
    tools = Tools(cfg, db, clock=lambda: NOW)
    assistant = Assistant(cfg, tools, ledger=MemoryLedger(), http=http, clock=lambda: NOW)
    reply = await assistant.answer("Что видели остальные?", event_id=event_id)
    assert reply.text == "Во дворе в это же время был тот же человек." and reply.model_calls == 2
    first, second = seen
    assert first["tools"] and first["chat_template_kwargs"] == {"enable_thinking": False}
    assert "event_id current" in first["messages"][0]["content"]
    tool_turn = second["messages"][-1]
    assert tool_turn["role"] == "tool" and "same_person_by_face" in tool_turn["content"]
    await db.close()


async def test_a_server_without_tools_gets_a_json_action_prompt(tmp_path: Path) -> None:
    db, cfg, _event = await setup(tmp_path)
    seen: list[dict[str, Any]] = []
    http = fake_model(
        [{"status": 400, "text": "tools are not supported by this template"},
         {"role": "assistant", "content": '{"tool": "find_events", "args": {"since": "-3h"}}'},
         {"role": "assistant", "content": '{"answer": "Два события, оба прохожие."}'}],
        seen,
    )  # fmt: skip
    assistant = Assistant(cfg, Tools(cfg, db, clock=lambda: NOW), ledger=MemoryLedger(),
                          http=http, clock=lambda: NOW)  # fmt: skip
    reply = await assistant.answer("Что было за последние три часа?")
    assert reply.text == "Два события, оба прохожие."
    assert "tools" not in seen[1] and '"tool"' in seen[1]["messages"][0]["content"]
    assert seen[2]["messages"][-1]["content"].startswith("Result of find_events:")
    await db.close()


# llama-server's refusal of a prompt over the slot, as it came on 21.11
CONTEXT_REFUSAL = json.dumps({"error": {
    "code": 400, "type": "exceed_context_size_error",
    "message": "request (2080 tokens) exceeds the available context size (2048 tokens), "
               "try increasing it",
    "n_prompt_tokens": 2080, "n_ctx": 2048,
}})  # fmt: skip


def test_tool_results_are_cut_to_leave_room_for_the_answer() -> None:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "s" * 1000},
        {"role": "user", "content": "что было?"},
        {"role": "tool", "tool_call_id": "a", "content": "x" * 700},
        {"role": "user", "content": "Result of find_events: " + "y" * 677},
        {"role": "tool", "tool_call_id": "b", "content": "short"},
    ]
    before = [len(m["content"]) for m in messages]
    assert fit_tool_results(messages, 2080, 2048)
    after = [len(m["content"]) for m in messages]
    assert after[:2] == before[:2] and after[4] == before[4], "only the long results are cut"
    assert after[2] < 700 and after[3] < 700 and after[2] == after[3]
    assert messages[2]["content"].endswith("…")
    # ~2600 chars for 2080 tokens: 282 tokens over 1798 (2048 less the answer) ≈ 420 chars
    assert 400 < (before[2] + before[3]) - (after[2] + after[3]) < 520
    sizes_unknown = [{"role": "tool", "content": "z" * 650}]
    assert fit_tool_results(sizes_unknown, None, None)
    assert len(sizes_unknown[0]["content"]) == 650 - 251 + 1, "half of what can go, and …"
    nothing_to_cut = [{"role": "tool", "content": "z" * 150}, {"role": "user", "content": "?"}]
    assert not fit_tool_results(nothing_to_cut, 2080, 2048)


async def test_found_events_over_the_slot_are_cut_and_asked_again(tmp_path: Path) -> None:
    db, cfg, _event = await setup(tmp_path)
    seen: list[dict[str, Any]] = []
    since = json.dumps({"since": "-3h"})
    call = {"id": "c1", "type": "function",
            "function": {"name": "find_events", "arguments": since}}  # fmt: skip
    http = fake_model(
        [{"role": "assistant", "content": "", "tool_calls": [call]},
         {"status": 400, "text": CONTEXT_REFUSAL},
         {"role": "assistant", "content": "Два события, оба прохожие."}],
        seen,
    )  # fmt: skip
    assistant = Assistant(cfg, Tools(cfg, db, clock=lambda: NOW), ledger=MemoryLedger(),
                          http=http, clock=lambda: NOW)  # fmt: skip
    reply = await assistant.answer("Что было за последние три часа?")
    assert reply.text == "Два события, оба прохожие." and reply.model_calls == 3
    refused, retried = seen[1]["messages"][-1]["content"], seen[2]["messages"][-1]["content"]
    assert len(retried) < len(refused) and retried.endswith("…")
    assert seen[2]["tools"], "still the native tools, not the JSON prompt"
    await db.close()


async def test_a_question_alone_over_the_slot_is_told_plainly(tmp_path: Path) -> None:
    db, cfg, _event = await setup(tmp_path)
    seen: list[dict[str, Any]] = []
    http = fake_model([{"status": 400, "text": CONTEXT_REFUSAL}], seen)
    assistant = Assistant(cfg, Tools(cfg, db, clock=lambda: NOW), ledger=MemoryLedger(),
                          http=http, clock=lambda: NOW)  # fmt: skip
    reply = await assistant.answer("Что было за последние три часа?")
    assert len(seen) == 1, "nothing to cut: no second try"
    assert t("assistant.err.context") in reply.text
    await db.close()


async def test_quick_answers_need_no_model(tmp_path: Path) -> None:
    db, cfg, event_id = await setup(tmp_path)
    own = await db.get_event(event_id)
    assert own is not None
    own_clip = own.source_ref
    http = fake_model([], [])  # any model call would fail the test
    days = []

    async def digest() -> str:
        days.append(1)
        return "Сегодня к 13:00\nТревог не было."

    sightings = [SimpleNamespace(at=T0.timestamp() + t, camera=c, face_px=60, source_id=ref)
                 for t, c, ref in ((110, "yard", "y"), (100, "street", str(own_clip)),
                                   (-3000, "door", "d"))]  # fmt: skip
    identities = SimpleNamespace(
        get=lambda n: SimpleNamespace(id=n, status="unknown", sightings=3, days=1, name=None),
        sightings=lambda n: sightings,
        resolve=lambda n: n,  # no merges here (ADR-0018)
    )
    tools = Tools(cfg, db, clock=lambda: NOW, digest=digest,
                  identities=identities)  # type: ignore[arg-type]  # fmt: skip
    assistant = Assistant(cfg, tools, ledger=MemoryLedger(), http=http, clock=lambda: NOW)
    where = await assistant.answer("Где ещё встречался этот человек?", event_id=event_id)
    assert where.fast and where.text.startswith("№7: всего 3 раза за 1 день"), where.text
    assert "yard" in where.text and "door" in where.text and "street" not in where.text
    tools.identities = None
    off = await assistant.answer("где ещё был этот человек", event_id=event_id)
    assert "выключены" in off.text, "said plainly, not invented"
    assert (await assistant.answer("что умеешь?")).text == can_do()
    today = await assistant.answer("Пришли сводку")
    assert today.fast and "Тревог не было" in today.text and days == [1]
    await db.close()


async def test_a_cloud_model_never_hears_a_name(tmp_path: Path) -> None:
    cfg = model_config(tmp_path, backend="cloud")
    db = Database(cfg.storage.database)
    await db.connect()
    own = clip_at(tmp_path / "b", "street", 100)
    event_id = await an_event(db, own, "street", 100)
    row = await db.get_event(event_id)
    assert row is not None and row.intent is not None
    row.intent["people"]["seen"] = [
        {"n": 1, "status": "known", "person": "sam", "name": "Sam", "score": 0.7},
        {"n": 2, "status": "unknown", "score": 0.2, "identity": {"id": 3, "name": "Соседка",
                                                                  "status": "familiar"}},
    ]  # fmt: skip
    await db.update_event(event_id, intent=row.intent)
    seen: list[dict[str, Any]] = []
    http = fake_model([{"role": "assistant", "content": "Двое: свой и знакомый №3."}], seen)
    tools = Tools(cfg, db, names=True, clock=lambda: NOW)
    assistant = Assistant(cfg, tools, ledger=MemoryLedger(), http=http, clock=lambda: NOW)
    await assistant.answer("Кто там был?", event_id=event_id)
    sent = json.dumps(seen, ensure_ascii=False)
    assert "one of us" in sent and "familiar #3" in sent
    assert "Sam" not in sent and "Соседка" not in sent
    await db.close()


def test_mcp_lists_and_calls_read_only_tools(tmp_path: Path) -> None:
    db, cfg, event_id = asyncio.run(setup(tmp_path))
    asyncio.run(db.close())

    app = FastAPI()
    app.include_router(mcp_router)
    runtime = SimpleNamespace(config=cfg, db=Database(cfg.storage.database), identities=None,
                              telegram=None)  # fmt: skip
    app.state.runtime = runtime
    app.dependency_overrides[auth_deps.current_principal] = lambda: ANONYMOUS_ADMIN
    with TestClient(app) as client:
        client.portal.call(runtime.db.connect)  # type: ignore[union-attr]

        def rpc(method: str, params: dict[str, Any] | None = None, rid: int = 1) -> Any:
            body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
            return client.post("/api/v1/mcp", json=body).json()

        hello = rpc("initialize", {"protocolVersion": "2025-06-18"})
        assert hello["result"]["serverInfo"]["name"] == "vidette"
        notice = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        note = client.post("/api/v1/mcp", json=notice)
        assert note.status_code == 202
        names = [t["name"] for t in rpc("tools/list")["result"]["tools"]]
        assert "find_events" in names and "mark_event" not in names and "send_clips" not in names
        detail = rpc("tools/call", {"name": "event_detail", "arguments": {"event_id": event_id}})
        data = detail["result"]["structuredContent"]
        assert data["all_cameras_url"] == f"/api/v1/events/{event_id}/linked.mp4"
        refused = rpc("tools/call", {"name": "mark_event", "arguments": {}})
        assert refused["error"]["code"] == -32602
        assert client.get("/api/v1/mcp").status_code == 405
        viewer = Principal(1, "v", "viewer", frozenset({"read:streams"}), "token")
        app.dependency_overrides[auth_deps.current_principal] = lambda: viewer
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        assert client.post("/api/v1/mcp", json=ping).status_code == 403
        client.portal.call(runtime.db.close)  # type: ignore[union-attr]


async def test_the_bot_answers_a_reply_to_an_alert(tmp_path: Path) -> None:
    from test_telegram import alert, bot, event

    b = await bot(tmp_path)
    event_id = await event(b, "20260115-101500")
    [row] = await alert(b, event_id)
    seen: list[dict[str, Any]] = []
    http = fake_model([{"role": "assistant", "content": "Это был щиток, ничего страшного."}], seen)
    assert b.service._assistant is not None
    b.service._assistant._http = http
    question = {
        "update_id": 9,
        "message": {
            "message_id": 77, "date": int(b.clock[0]), "chat": {"id": row.chat_id},
            "text": "Что там происходило?", "reply_to_message": {"message_id": row.message_id},
        },
    }  # fmt: skip
    await b.service.handle_update(question)
    await asyncio.gather(*b.service._work)
    answer = b.fake.last("sendMessage").params
    assert answer["text"] == "Это был щиток, ничего страшного."
    assert answer["reply_parameters"]["message_id"] == 77
    assert event_id in json.dumps(seen[0]["messages"][0], ensure_ascii=False)
    stranger = dict(question, update_id=10)
    stranger["message"] = dict(question["message"], chat={"id": 9999})
    before = len(b.fake.calls)
    await b.service.handle_update(stranger)
    assert len(b.fake.calls) == before and not b.service._work, "strangers get nothing"
    await b.db.close()


def _fake_originals(made: list[Original], asked: list[Any]) -> Any:
    async def fake(linked: Any, config: Any, *, now: float | None = None) -> list[Original]:
        asked.append(linked)
        return made

    return fake


async def test_send_clips_says_the_window_and_knows_cameras_by_name(tmp_path: Path) -> None:
    db, cfg, event_id = await setup(tmp_path)
    tools = Tools(cfg, db, camera_name=str.upper, clock=lambda: NOW)
    spec = next(s for s in tools.specs() if s["name"] == "send_clips")
    props = spec["parameters"]["properties"]
    assert props["before"]["description"] == "seconds before, default 15"
    assert props["after"]["description"] == "seconds after, default 45"
    tools.current = event_id
    around = (await tools.call("clips_at", {"time": "current", "cameras": ["Yard"]})).data
    assert [c["cam"] for c in around["clips"]] == ["YARD"], "by the shown name, not the event's"
    with pytest.raises(ToolError) as refused:
        await tools.call("clips_at", {"time": "current", "cameras": ["garage"]})
    assert "garage" in str(refused.value) and "YARD" in str(refused.value)
    await db.close()


async def test_high_quality_sends_each_camera_as_it_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, cfg, event_id = await setup(tmp_path)
    at = T0.timestamp()
    made = [Original("street", tmp_path / "s.mp4", at + 100, at + 130, 3840, 2160, False),
            Original("yard", tmp_path / "y.mp4", at + 110, at + 130, 2560, 1440, True)]  # fmt: skip
    asked: list[Any] = []
    monkeypatch.setattr(tools_module, "originals", _fake_originals(made, asked))
    tools = Tools(cfg, db, camera_name=str.upper, clock=lambda: NOW)
    tools.current = event_id
    sent = await tools.call(
        "send_clips", {"event_id": "current", "quality": "high", "before": 30, "after": "30"}
    )
    window = asked[0].window
    assert (window.end - window.moment, window.moment - window.start) == (30, 30)
    assert [m.size for m in sent.media] == [(3840, 2160), (2560, 1440)]
    assert sent.media[0].caption == t("original.caption", camera="STREET", span="12:01:40–12:02:10")
    assert "1440p" in sent.media[1].caption, "a video made smaller says so"
    assert sent.data["video"].startswith("sent as recorded: STREET 12:01:40–12:02:10")
    await db.close()


async def test_a_video_asked_for_in_detail_goes_to_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, cfg, event_id = await setup(tmp_path)
    at = T0.timestamp()
    made = [Original("yard", tmp_path / "y.mp4", at + 110, at + 160, 1920, 1080, False)]
    asked: list[Any] = []
    monkeypatch.setattr(tools_module, "originals", _fake_originals(made, asked))
    seen: list[dict[str, Any]] = []
    args = json.dumps({"event_id": "current", "cameras": ["yard"], "quality": "high",
                       "after": 60})  # fmt: skip
    call = {"id": "c1", "type": "function", "function": {"name": "send_clips", "arguments": args}}
    http = fake_model(
        [{"role": "assistant", "content": "", "tool_calls": [call]},
         {"role": "assistant", "content": "Двор, минута после, в полном качестве."}],
        seen,
    )  # fmt: skip
    assistant = Assistant(cfg, Tools(cfg, db, clock=lambda: NOW), ledger=MemoryLedger(),
                          http=http, clock=lambda: NOW)  # fmt: skip
    reply = await assistant.answer(
        "Пришли другие камеры в высоком качестве, ещё 15 секунд", event_id=event_id
    )
    assert len(seen) == 2, "not the quick mosaic: the model, with the details"
    assert [m.path.name for m in reply.media] == ["y.mp4"]
    assert [c.camera for c in asked[0].clips] == ["yard"], "only the camera asked for"
    assert "send_clips with before, after, cameras or quality" in seen[0]["messages"][0]["content"]
    await db.close()


async def test_a_time_with_no_clip_is_not_a_time_nobody_was_there(tmp_path: Path) -> None:
    """15.12: a man stood still by a fence between two street clips; asked for that minute,
    the bot said the camera registered nothing. A gap says there is no clip, why someone
    may still have been there, and the nearest clips on either side."""
    cfg = model_config(tmp_path)
    db = Database(cfg.storage.database)
    await db.connect()
    clip_at(tmp_path / "b", "street", 100)  # 12:01:40–12:01:48: he walks in
    clip_at(tmp_path / "b", "street", 200)  # 12:03:20–12:03:28: someone walks past him
    clip_at(tmp_path / "c", "yard", 150)  # another camera recorded something then
    tools = Tools(cfg, db, camera_name=str.upper, clock=lambda: NOW)
    asked = {"time": "12:02:30", "cameras": ["street"]}
    around = (await tools.call("clips_at", asked)).data
    assert around["clips"] == []
    said = around["no_clip"]
    assert said.startswith("STREET: записи за 12:02:15–12:03:15 нет")
    assert "неподвижно стоящий человек запись не запускает" in said
    assert "STREET — до: 12:01:40–12:01:48, после: 12:03:20–12:03:28" in said
    sent = await tools.call("send_clips", asked)
    assert sent.media == [] and sent.data["video"].startswith("nothing to send")
    assert sent.data["no_clip"] == said
    everyone = (await tools.call("clips_at", {"time": "12:02:30"})).data
    assert [c["cam"] for c in everyone["clips"]] == ["YARD"]
    assert everyone["no_clip"].startswith("DOOR, STREET: записи за")
    nowhere = "DOOR — до: нет в пределах двух часов, после: нет в пределах двух часов"
    assert nowhere in everyone["no_clip"]
    await db.close()


async def test_around_an_event_a_silent_camera_gets_no_gap_line(tmp_path: Path) -> None:
    db, cfg, event_id = await setup(tmp_path)
    tools = Tools(cfg, db, camera_name=str.upper, clock=lambda: NOW)
    tools.current = event_id
    around = (await tools.call("clips_at", {"time": "current"})).data
    assert "no_clip" not in around and around["nothing_from"] == ["DOOR"]
    await db.close()


async def test_the_model_is_told_a_gap_is_not_an_empty_street(tmp_path: Path) -> None:
    cfg = model_config(tmp_path)
    db = Database(cfg.storage.database)
    await db.connect()
    clip_at(tmp_path / "b", "street", 100)
    seen: list[dict[str, Any]] = []
    call = {"id": "c1", "type": "function",
            "function": {"name": "send_clips",
                         "arguments": json.dumps({"time": "12:02:30", "after": 60})}}  # fmt: skip
    http = fake_model(
        [{"role": "assistant", "content": "", "tool_calls": [call]},
         {"role": "assistant", "content": "Записи за это время нет."}],
        seen,
    )  # fmt: skip
    assistant = Assistant(cfg, Tools(cfg, db, clock=lambda: NOW), ledger=MemoryLedger(),
                          http=http, clock=lambda: NOW)  # fmt: skip
    await assistant.answer("Пришли видео с 12:02 до 12:03")
    system = seen[0]["messages"][0]["content"]
    assert "a person standing still starts no recording" in system
    assert "never say a camera saw or registered nothing" in system
    tool_turn = seen[1]["messages"][-1]
    assert "неподвижно стоящий человек" in tool_turn["content"]
    await db.close()
