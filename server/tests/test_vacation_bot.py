"""The bot's /vacation and the storage lines of /status (ADR-0035)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_telegram import OWNER, bot, command

from vidette.vacation import read_vacation, vacation_path


def press(data: str, message_id: int, *, chat: int = OWNER) -> dict[str, Any]:
    return {
        "update_id": 9,
        "callback_query": {
            "id": "cb9",
            "from": {"id": chat},
            "data": data,
            "message": {"message_id": message_id, "chat": {"id": chat}},
        },
    }


async def test_vacation_by_command_and_by_button_and_in_status(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    path = vacation_path(b.config.storage.database)
    try:

        def last_text() -> str:
            return str(b.fake.all("sendMessage")[-1].params["text"])

        await b.service.handle_update(command("/vacation"))
        sent = b.fake.all("sendMessage")[-1].params
        assert sent["text"].startswith("Отпуск выключен.")
        assert sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "v:on"

        await b.service.handle_update(press("v:on", 77))
        assert read_vacation(path) is not None
        edited = b.fake.all("editMessageText")[-1].params
        assert edited["text"].startswith("🏖 Отпуск включён")
        assert "v:off" in str(edited["reply_markup"])
        assert b.fake.all("answerCallbackQuery")[-1].params["text"] == "Отпуск включён"

        await b.service.handle_update(command("/status", age=-600))
        status = next(c.params["text"] for c in reversed(b.fake.all("sendMessage"))
                      if c.params["text"].startswith("📊"))  # fmt: skip
        assert "🏖 Отпуск с " in status and "/vacation off" in status

        await b.service.handle_update(command("/отпуск off"))
        assert read_vacation(path) is None and last_text().startswith("Отпуск выключен:")
        await b.service.handle_update(command("/vacation on", chat=OWNER))
        assert read_vacation(path) is not None and last_text().startswith("🏖 Отпуск включён")
        await b.service.handle_update(press("v:off", 78, chat=12345))  # a stranger's press
        assert read_vacation(path) is not None
    finally:
        await b.service.api.aclose()
        await b.db.close()
