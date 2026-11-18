"""A tool marker the model writes as text («[tool: send_clips]», 18.11) is run as the call
it names and never sent to the chat; "send more video" needs no model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_assistant import NOW, fake_model
from test_assistant import setup as assistant_setup

from vidette.assistant.agent import Assistant, clean_answer, echoed_call
from vidette.assistant.tools import Tools
from vidette.vlm.budget import MemoryLedger


def test_a_tool_marker_is_never_an_answer_but_is_run() -> None:
    for marker in ("[tool: send_clips]", "[tool:send_clips]", "tool: send_clips",
                   '[tool_call: send_clips {"event_id": "current"}]'):  # fmt: skip
        assert clean_answer(marker) == "", marker
    assert clean_answer("Вот видео. [tool: send_clips]") == "Вот видео."
    assert clean_answer("Время: 22:17, [1] у двери") == "Время: 22:17, [1] у двери"
    assert echoed_call("[tool: send_clips]") == ("send_clips", {})
    assert echoed_call('[tool: event_detail {"event_id": "current"}]') == (
        "event_detail", {"event_id": "current"}
    )  # fmt: skip


async def test_a_model_writing_a_tool_marker_sends_clips_and_words(tmp_path: Path) -> None:
    db, cfg, event_id = await assistant_setup(tmp_path)
    seen: list[dict[str, Any]] = []
    http = fake_model(
        [{"role": "assistant", "content": "[tool: send_clips]"},
         {"role": "assistant", "content": "Отправил записи со всех камер."}],
        seen,
    )  # fmt: skip
    tools = Tools(cfg, db, clock=lambda: NOW)
    assistant = Assistant(cfg, tools, ledger=MemoryLedger(), http=http, clock=lambda: NOW)
    reply = await assistant.answer("покажи, что там было", event_id=event_id)
    assert "[tool" not in reply.text and reply.text == "Отправил записи со всех камер."
    assert len(seen) == 2, "the marker was run as the call it names"
    await db.close()


async def test_send_more_video_is_answered_without_the_model(tmp_path: Path) -> None:
    db, cfg, event_id = await assistant_setup(tmp_path)
    seen: list[dict[str, Any]] = []
    tools = Tools(cfg, db, clock=lambda: NOW)
    assistant = Assistant(
        cfg, tools, ledger=MemoryLedger(), http=fake_model([], seen), clock=lambda: NOW
    )
    reply = await assistant.answer("отправь больше видео", event_id=event_id)
    assert reply.fast and not seen and "[tool" not in reply.text
    await db.close()
