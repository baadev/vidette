"""Labelling one clip at a time and the camera behind each clip (docs/label.md: In
Telegram, Cameras): devices and quality, the review queue, answers that are the same labels
a contact sheet's reply wrote, the bot's /label flow with a fake Bot API, the daily offer,
and the eval's filters. Nothing here touches the network."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fakes.telegram_api import Call
from test_telegram import OWNER, Bot, bot, command

from vidette.__main__ import main
from vidette.core.config import VidetteConfig
from vidette.eval.dataset import DatasetError, load_dataset
from vidette.eval.devices import (
    DeviceFilter,
    DevicePeriod,
    check_periods,
    device_for,
    parse_devices,
    render_devices,
)
from vidette.ffmpeg import probe
from vidette.label import labels_file
from vidette.label.queue import answer, queue, text_answer
from vidette.telegram.excerpt import small_excerpt

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

SWAP = datetime(2026, 1, 15, 10, 0).astimezone()  # the camera was swapped here
BEFORE, AFTER = SWAP - timedelta(hours=3), SWAP + timedelta(hours=5)
SWAPPED = (  # a template: {camera} is filled in, {{…}} become YAML flow maps
    "devices:\n"
    "  {camera}:\n"
    f"    - {{{{vendor: eufy, until: {SWAP.isoformat()}}}}}\n"
    f"    - {{{{vendor: reolink, model: RLC-510A, quality: good, since: {SWAP.isoformat()}}}}}\n"
)


def make_set(
    root: Path,
    entries: list[tuple[str, datetime, str | None]],
    *,
    camera: str = "porch",
    devices: str | None = SWAPPED,
    clips: dict[str, Path] | None = None,
) -> Path:
    """A dataset like `vidette collect` + `label draft` leave: (id, when, the model's
    proposal or None for "unclear") per entry, all drafts waiting for review."""
    root.mkdir(parents=True, exist_ok=True)
    labels_file.create(root, observed_hours=None)
    text = (root / "labels.yaml").read_text()
    if devices:
        text = labels_file.set_devices(text, devices.format(camera=camera))
    blocks = []
    for number, (entry_id, at, proposal) in enumerate(entries, start=1):
        clip = root / "clips" / f"{entry_id}.mp4"
        clip.parent.mkdir(exist_ok=True)
        if clips and entry_id in clips:
            shutil.copy(clips[entry_id], clip)
        else:
            clip.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        draft = {"by": "vlm-local fake", "scenario": proposal or "unclear",
                 "description": "Человек идёт вдоль стены.", "confidence": 0.7}  # fmt: skip
        entry = {
            "id": entry_id, "scenario": proposal or "unlabelled", "status": "draft",
            "number": number, "camera": camera, "at": at, "media": [f"clips/{entry_id}.mp4"],
            "draft": draft,
        }  # fmt: skip
        blocks.append(labels_file.render_entry(entry))
    labels_file.write_validated(root, labels_file.append_entries(text, blocks))
    return root


# --- devices ----------------------------------------------------------------------------


def test_a_swapped_camera_splits_its_clips_by_time_and_eufy_reads_as_weak() -> None:
    devices = parse_devices(
        {"porch": [{"vendor": "eufy", "until": SWAP}, {"vendor": "reolink", "since": SWAP}]}
    )
    old, new = device_for(devices, "porch", BEFORE), device_for(devices, "porch", AFTER)
    assert old is not None and (old.vendor, old.quality, old.retired) == ("eufy", "weak", True)
    assert new is not None and (new.vendor, new.quality, new.retired) == (
        "reolink", "unknown", False)  # fmt: skip
    assert device_for(devices, "porch", SWAP) == new  # `since` is inclusive
    assert device_for(devices, "yard", AFTER) is None  # not declared
    # A camera about to be replaced: still recording, its clips no longer reviewed.
    going = parse_devices({"door": [{"vendor": "eufy", "replaced": True}]})
    found = device_for(going, "door", AFTER)
    assert found is not None and found.retired and found.quality == "weak"


def test_periods_must_not_overlap_and_the_block_round_trips() -> None:
    periods = {"porch": [DevicePeriod(vendor="eufy"), DevicePeriod(vendor="reolink", since=SWAP)]}
    assert check_periods(periods) and "overlap" in check_periods(periods)[0]
    with pytest.raises(ValueError, match="later than"):
        DevicePeriod(vendor="eufy", since=SWAP, until=BEFORE)
    with pytest.raises(ValueError, match=r"devices\.porch"):
        parse_devices({"porch": [{"vendor": "Eufy Cam"}]})
    good = parse_devices(
        {"porch": [{"vendor": "eufy", "until": SWAP},
                   {"vendor": "reolink", "model": "RLC-510A", "since": SWAP}]}
    )  # fmt: skip
    text = render_devices(good)
    assert "{vendor: reolink, model: RLC-510A, since: " in text
    import yaml

    assert parse_devices(yaml.safe_load(text)["devices"]) == good


def test_filters_by_quality_vendor_model_and_replaced() -> None:
    devices = parse_devices(
        {"porch": [{"vendor": "eufy", "until": SWAP},
                   {"vendor": "reolink", "model": "RLC-510A", "quality": "good", "since": SWAP}]}
    )  # fmt: skip
    old, new = device_for(devices, "porch", BEFORE), device_for(devices, "porch", AFTER)
    assert DeviceFilter().admits(old) and DeviceFilter().admits(None)
    assert not DeviceFilter(retired=False).admits(old)
    good = DeviceFilter.of(["good"])
    assert good.admits(new) and not good.admits(old) and not good.admits(None)
    assert DeviceFilter.of(["unknown"]).admits(None)
    assert DeviceFilter.of(devices=["RLC-510a"]).admits(new)
    assert not DeviceFilter.of(devices=["reolink"]).admits(old)
    assert DeviceFilter.of(["good"], ["reolink"], retired=False).describe() == (
        "quality good, device reolink, no replaced cameras"
    )
    with pytest.raises(ValueError, match="use weak, good, unknown"):
        DeviceFilter.of(["blurry"])


def test_labels_yaml_declares_devices_and_the_dataset_filters_by_them(tmp_path: Path) -> None:
    root = make_set(tmp_path / "porch", [("a", BEFORE, "passer_by"), ("b", AFTER, "cat")])
    dataset = load_dataset(root)
    assert [d.vendor if d else None for d in map(dataset.device, dataset.labels.entries)] == [
        "eufy", "reolink"]  # fmt: skip
    only_good = dataset.only(DeviceFilter.of(["good"]))
    assert [e.id for e in only_good.labels.entries] == ["b"]
    assert only_good.labels.description is not None and "[quality good]" in (
        only_good.labels.description
    )
    # Overlapping periods are refused with the camera's name, like any invalid labels.yaml.
    text = (root / "labels.yaml").read_text().replace(f"until: {SWAP.isoformat()}", "")
    (root / "labels.yaml").write_text(text.replace("{vendor: eufy, }", "{vendor: eufy}"))
    with pytest.raises(DatasetError, match="overlap"):
        load_dataset(root)


def test_the_devices_command_shows_counts_and_records_a_swap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_set(tmp_path / "porch", [("a", BEFORE, "passer_by")], devices=None)
    labels_text = (root / "labels.yaml").read_text()
    assert main(["label", "devices", str(root), "--vendor", "eufy", "--replaced"]) == 0
    assert main(["label", "devices", str(root), "--vendor", "reolink", "--model", "RLC-510A",
                 "--since", SWAP.isoformat()]) == 0  # fmt: skip
    periods = load_dataset(root).labels.devices["porch"]
    assert [(p.vendor, p.since, p.until) for p in periods] == [
        ("eufy", None, SWAP), ("reolink", SWAP, None)]  # fmt: skip
    # Only the devices block was added; everything else is as it was.
    after = (root / "labels.yaml").read_text()
    assert after.split("entries:")[1] == labels_text.split("entries:")[1]
    assert after.split("# The hardware behind")[0] == labels_text.split("entries:")[0]
    capsys.readouterr()
    assert main(["label", "devices", str(root)]) == 0
    out = capsys.readouterr().out
    assert "porch: eufy, quality weak, replaced" in out
    assert "porch eufy (weak, replaced): 1 entries, 1 waiting, 0 reviewed" in out


# --- the queue and the answers ----------------------------------------------------------


def test_the_queue_is_newest_first_without_replaced_cameras(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    porch = make_set(tmp_path / "porch", [
        ("old", BEFORE, "passer_by"), ("new1", AFTER, "cat"),
        ("new2", AFTER + timedelta(minutes=5), None),
    ])  # fmt: skip
    eufy_yard = "devices:\n  yard:\n    - {{vendor: eufy}}\n"
    yard = make_set(tmp_path / "yard", [("y1", AFTER + timedelta(minutes=1), "dog")],
                    camera="yard", devices=eufy_yard)  # fmt: skip
    items = queue([porch, yard])
    assert [i.entry_id for i in items] == ["new2", "y1", "new1"]
    assert [i.proposal for i in items] == [None, "dog", "cat"]
    assert items[1].device is not None and items[1].device.quality == "weak"
    assert [i.entry_id for i in queue([porch, yard], DeviceFilter.of(["good"]))] == [
        "new2", "new1"]  # fmt: skip
    assert len(queue([porch], DeviceFilter())) == 3  # replaced ones too when asked
    assert main(["label", "queue", str(porch), str(yard), "--device", "eufy"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("1 waiting (device eufy, no replaced cameras): yard 1")
    assert "yard #1 y1" in out and "eufy (weak)" in out


def test_answers_are_the_same_labels_a_sheet_reply_writes(tmp_path: Path) -> None:
    root = make_set(tmp_path / "porch", [
        ("a", AFTER, "passer_by"), ("b", AFTER, "cat"), ("c", AFTER, None), ("d", AFTER, None),
    ])  # fmt: skip
    assert answer(root, "a", "ok").scenario == "passer_by"
    done = answer(root, "b", "courier_at_door")
    assert (done.scenario, done.accepted) == ("courier_at_door", False)
    assert answer(root, "c", "?").scenario == "unlabelled"
    noted = answer(root, "d", "other", scenarios={"person_at_house": "a person stops"},
                   note="a neighbour waters the plants")  # fmt: skip
    assert noted.scenario == "other"
    again = answer(root, "a", "cat")  # a second tap changes nothing
    assert again.already and again.scenario == "passer_by"
    fixed = answer(root, "b", "ok", again=True)  # a correction: the draft was right after all
    assert (fixed.scenario, fixed.accepted, fixed.already) == ("cat", True, False)
    entries = {e.id: e for e in load_dataset(root).labels.entries}
    assert all(e.status == "reviewed" for e in entries.values())
    assert entries["d"].notes == "a neighbour waters the plants"
    assert "person_at_house" in load_dataset(root).labels.scenarios
    scored = load_dataset(root).scored_entries
    assert sorted(e.id for e in scored) == ["a", "b", "d"]  # "?" is reviewed, not scored


def test_the_guess_line_is_short_and_without_internal_notes() -> None:
    from vidette.telegram.review import LINE_MAX, _short

    said = "[passer_by vs live other] Велосипедист проехал мимо дома. " + "Дальше " * 40
    line = _short(said)
    assert line == "Велосипедист проехал мимо дома."
    assert len(_short("слово " * 60)) <= LINE_MAX + 1 and _short("слово " * 60).endswith("…")
    assert _short(None) == ""


def test_a_typed_answer_is_a_scenario_when_it_can_be(tmp_path: Path) -> None:
    root = make_set(tmp_path / "porch", [("a", AFTER, None)])
    labels = load_dataset(root).labels
    titles = {"passer_by": "прохожие"}
    assert text_answer("не знаю", labels) == ("?", None)
    assert text_answer("Курьер", labels) == ("courier_at_door", None)
    assert text_answer("прохожие", labels, titles) == ("passer_by", None)
    assert text_answer("кот на заборе", labels) == ("cat", "кот на заборе")
    labels.scenarios["other"] = "none of the scenarios"
    assert text_answer("сосед поливает цветы", labels) == ("other", "сосед поливает цветы")


# --- the bot ----------------------------------------------------------------------------


async def make_video(path: Path, seconds: int, size: str = "1920x1080") -> Path:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
        "-i", f"testsrc2=size={size}:rate=10", "-t", str(seconds), "-c:v", "libx264",
        "-pix_fmt", "yuv420p", "-g", "10", str(path),
    )  # fmt: skip
    assert await proc.wait() == 0
    return path


async def settle(b: Bot) -> None:
    """Wait for everything the bot started in the background (the next clip)."""
    for _ in range(20):
        work = list(b.service._work)
        if not work:
            return
        await asyncio.gather(*work, return_exceptions=True)


def press(message_id: int, data: str, caption: str, *, update: int = 30) -> dict[str, Any]:
    return {
        "update_id": update,
        "callback_query": {
            "id": f"cb{update}", "from": {"id": OWNER}, "data": data,
            "message": {"message_id": message_id, "chat": {"id": OWNER}, "caption": caption},
        },
    }  # fmt: skip


def shown(call: Call) -> tuple[str, list[str]]:
    """A sent clip's caption and its buttons' callback data."""
    markup = json.loads(call.params["reply_markup"])
    data = [button["callback_data"] for row in markup["inline_keyboard"] for button in row]
    return call.params["caption"], data


async def session(b: Bot) -> dict[str, Any]:
    raw = await b.db.get_meta(f"telegram.review:{OWNER}")
    return json.loads(raw) if raw else {}


@needs_ffmpeg
async def test_label_sends_one_small_clip_at_a_time_and_each_answer_is_a_label(
    tmp_path: Path,
) -> None:
    long = await make_video(tmp_path / "long.mp4", 22)
    b = await bot(tmp_path)
    root = make_set(b.root, [
        ("e1", AFTER + timedelta(minutes=3), "passer_by"),
        ("e2", AFTER + timedelta(minutes=2), "household_member"),
        ("e3", AFTER + timedelta(minutes=1), None),
        ("gone", BEFORE, "passer_by"),  # the replaced camera: never offered
    ], camera="front_door", clips=dict.fromkeys(("e1", "e2", "e3", "gone"), long))  # fmt: skip
    try:
        await b.service.handle_update(command("/разметка", thread=11))
        await settle(b)
        (first,) = b.fake.all("sendVideo")
        caption, buttons = shown(first)
        assert caption.startswith("🏷 1 из 3 · Дверь · ")
        assert "Похоже: прохожие. Человек идёт вдоль стены." in caption
        assert buttons == [f"l:0:e1:{c}" for c in ("ok", "al", "cu", "hh", "an", "ot")]
        assert first.params["message_thread_id"] == "11"
        name, video = first.files["file"]
        clip = tmp_path / name
        clip.write_bytes(video)
        info = await probe(clip)
        assert info.codec == "h264" and info.height == 720 and info.duration_s <= 15.5

        # «курьер»: the label is written, the message says so and loses its buttons, the
        # next clip comes.
        msg = (await session(b))["msg"]
        await b.service.handle_update(press(msg, "l:0:e1:cu", caption))
        await settle(b)
        edit = b.fake.last("editMessageCaption")
        assert edit.params["caption"].endswith("\n✓ курьер")
        assert edit.params["reply_markup"]["inline_keyboard"] == [
            [{"text": "↩️ исправить", "callback_data": "l:0:e1:fx"}]]  # fmt: skip
        assert b.fake.last("answerCallbackQuery").params["text"] == "Записал: курьер"
        entry = next(e for e in load_dataset(root).labels.entries if e.id == "e1")
        assert (entry.scenario, entry.status) == ("courier_at_door", "reviewed")
        assert len(b.fake.all("sendVideo")) == 2
        caption2, _ = shown(b.fake.last("sendVideo"))
        assert caption2.startswith("🏷 2 из 3")

        # A second tap on the first clip changes nothing and sends nothing.
        await b.service.handle_update(press(msg, "l:0:e1:an", caption, update=31))
        await settle(b)
        assert b.fake.last("answerCallbackQuery").params["text"] == "Уже отмечено: курьер"
        assert len(b.fake.all("sendVideo")) == 2
        entry = next(e for e in load_dataset(root).labels.entries if e.id == "e1")
        assert entry.scenario == "courier_at_door"

        # «тревога» on a guess that does not alert: pick which alert it was.
        msg2 = (await session(b))["msg"]
        await b.service.handle_update(press(msg2, "l:0:e2:al", caption2, update=32))
        picker = b.fake.last("editMessageReplyMarkup").params["reply_markup"]
        texts = [btn["text"] for row in picker["inline_keyboard"] for btn in row]
        assert texts == ["touching equipment", "door or gate attempt", "person at house",
                         "← назад"]  # fmt: skip
        assert b.fake.last("answerCallbackQuery").params["text"] == "Что именно?"
        await b.service.handle_update(press(msg2, "l:0:e2:s:1", caption2, update=33))
        await settle(b)
        entry = next(e for e in load_dataset(root).labels.entries if e.id == "e2")
        assert entry.scenario == "door_or_gate_attempt"

        # No guess: no «ок»; «другое» asks, the typed answer is kept as the note.
        caption3, buttons3 = shown(b.fake.last("sendVideo"))
        assert "Модель не уверена" in caption3 and "l:0:e3:ok" not in buttons3
        msg3 = (await session(b))["msg"]
        await b.service.handle_update(press(msg3, "l:0:e3:ot", caption3, update=34))
        prompt = b.fake.last("sendMessage")
        assert prompt.params["reply_markup"]["force_reply"] is True
        await b.service.handle_update({"update_id": 35, "message": {
            "message_id": 77, "date": 0, "chat": {"id": OWNER}, "text": "сосед поливает цветы",
            "reply_to_message": {"message_id": b.fake.next_id},
        }})  # fmt: skip
        await settle(b)
        entry = next(e for e in load_dataset(root).labels.entries if e.id == "e3")
        assert (entry.scenario, entry.notes) == ("other", "сосед поливает цветы")
        assert b.fake.last("editMessageCaption").params["caption"].endswith(
            "✓ другое: сосед поливает цветы"
        )
        assert b.fake.last("sendMessage").params["text"] == "🏷 Готово, всё размечено. Спасибо!"
        assert await session(b) == {}
        assert len(b.fake.all("sendVideo")) == 3  # the replaced camera's clip never came
        gone = next(e for e in load_dataset(root).labels.entries if e.id == "gone")
        assert gone.status == "draft"
    finally:
        await b.service.api.aclose()
        await b.db.close()


def markup_of(call: Call) -> list[str]:
    """The callback data of every button an edit left under a message."""
    markup = call.params["reply_markup"]
    markup = json.loads(markup) if isinstance(markup, str) else markup
    return [button["callback_data"] for row in markup["inline_keyboard"] for button in row]


def entry_of(root: Path, entry_id: str) -> Any:
    return next(e for e in load_dataset(root).labels.entries if e.id == entry_id)


async def test_an_answer_is_corrected_once_with_the_same_edit_as_label_apply(
    tmp_path: Path,
) -> None:
    b = await bot(tmp_path)
    root = make_set(b.root, [
        ("e1", AFTER + timedelta(minutes=2), "passer_by"),
        ("e2", AFTER + timedelta(minutes=1), None),
    ], camera="front_door")  # fmt: skip
    caption = "🏷 1 из 2 · Дверь · 20.11 07:04\nПохоже: прохожие."
    # The session has moved on to another clip: a correction must leave it there.
    on_screen = {"sid": "s1", "items": [[0, "e1"], [0, "e2"]], "pos": 1, "thread": None,
                 "started": 0.0, "msg": 601}  # fmt: skip
    await b.db.set_meta(f"telegram.review:{OWNER}", json.dumps(on_screen))
    try:
        # A mis-tap: «животное». The message keeps "✓ животное" and one button, ↩️.
        await b.service.handle_update(press(500, "l:0:e1:an", caption, update=50))
        await settle(b)
        closed = b.fake.last("editMessageCaption")
        assert closed.params["caption"].endswith("\n✓ животное")
        assert markup_of(closed) == ["l:0:e1:fx"]
        assert closed.params["reply_markup"]["inline_keyboard"][0][0]["text"] == "↩️ исправить"
        twin = tmp_path / "twin"  # the same set, to be corrected by `label apply`
        shutil.copytree(root, twin)

        # A stray answer without ↩️ still changes nothing.
        answered = caption + "\n✓ животное"
        await b.service.handle_update(press(500, "l:0:e1:hh", answered, update=51))
        assert b.fake.last("answerCallbackQuery").params["text"] == "Уже отмечено: животное"
        assert entry_of(root, "e1").scenario == "animal"

        # ↩️: the six buttons for the same clip come back.
        await b.service.handle_update(press(500, "l:0:e1:fx", answered, update=52))
        assert markup_of(b.fake.last("editMessageReplyMarkup")) == [
            f"l:0:e1:{c}" for c in ("ok", "al", "cu", "hh", "an", "ot")]  # fmt: skip
        assert b.fake.last("answerCallbackQuery").params["text"] == "Выберите верный ответ"

        # «свои»: the label is overwritten, "✓ свои" replaces "✓ животное", ↩️ stays.
        await b.service.handle_update(press(500, "l:0:e1:hh", answered, update=53))
        await settle(b)
        assert b.fake.last("answerCallbackQuery").params["text"] == "Исправил: свои"
        fixed = b.fake.last("editMessageCaption")
        assert fixed.params["caption"] == caption + "\n✓ свои"
        assert markup_of(fixed) == ["l:0:e1:fx"]
        assert main(["label", "apply", str(twin), "1 свои"]) == 0
        assert entry_of(root, "e1") == entry_of(twin, "e1")  # the same edit as label apply
        assert (entry_of(root, "e1").scenario, entry_of(root, "e1").status) == (
            "household_member", "reviewed")  # fmt: skip

        # A double tap on the correction's buttons applies nothing more.
        await b.service.handle_update(press(500, "l:0:e1:cu", answered, update=54))
        await settle(b)
        assert b.fake.last("answerCallbackQuery").params["text"] == "Уже отмечено: свои"
        assert entry_of(root, "e1").scenario == "household_member"
        # No next clip, no "done": the session is where it was.
        assert b.fake.all("sendVideo") == [] and b.fake.all("sendMessage") == []
        assert await session(b) == on_screen

        # «другое» while correcting: the typed words are the answer, once.
        await b.service.handle_update(press(500, "l:0:e1:fx", answered, update=55))
        await b.service.handle_update(press(500, "l:0:e1:ot", answered, update=56))
        prompt = b.fake.last("sendMessage")
        assert prompt.params["reply_markup"]["force_reply"] is True
        await b.service.handle_update({"update_id": 57, "message": {
            "message_id": 77, "date": 0, "chat": {"id": OWNER}, "text": "кот на заборе",
            "reply_to_message": {"message_id": b.fake.next_id},
        }})  # fmt: skip
        await settle(b)
        assert (entry_of(root, "e1").scenario, entry_of(root, "e1").notes) == (
            "cat", "кот на заборе")  # fmt: skip
        assert b.fake.last("editMessageCaption").params["caption"].endswith("\n✓ кот")
        assert await session(b) == on_screen

        # The window: 48 h after the last answer, ↩️ only takes its button away.
        b.clock[0] += 48 * 3600 + 60
        await b.service.handle_update(press(500, "l:0:e1:fx", answered, update=58))
        assert b.fake.last("answerCallbackQuery").params["text"].startswith(
            "Ответу больше 48 ч"
        )
        assert markup_of(b.fake.last("editMessageReplyMarkup")) == []
        assert entry_of(root, "e1").scenario == "cat"
    finally:
        await b.service.api.aclose()
        await b.db.close()


async def test_a_correction_left_open_closes_with_the_window(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    root = make_set(b.root, [("e1", AFTER, "passer_by")], camera="front_door")
    caption = "🏷 1 из 1 · Дверь\nПохоже: прохожие."
    try:
        await b.service.handle_update(press(500, "l:0:e1:ok", caption, update=60))
        await settle(b)
        assert entry_of(root, "e1").scenario == "passer_by"
        b.clock[0] += 47 * 3600
        await b.service.handle_update(press(500, "l:0:e1:fx", caption, update=61))
        stored = json.loads(await b.db.get_meta(f"telegram.review_answers:{OWNER}") or "{}")
        assert stored["500"]["fix"] is True and stored["500"]["e"] == "e1"  # survives a restart
        b.clock[0] += 2 * 3600  # the six buttons were left there past the window
        await b.service.handle_update(press(500, "l:0:e1:an", caption, update=62))
        assert b.fake.last("answerCallbackQuery").params["text"] == "Уже отмечено: прохожие"
        assert markup_of(b.fake.last("editMessageCaption")) == []  # no ↩️ any more
        assert entry_of(root, "e1").scenario == "passer_by"
    finally:
        await b.service.api.aclose()
        await b.db.close()


async def test_label_with_nothing_waiting_says_so_and_strangers_get_nothing(
    tmp_path: Path,
) -> None:
    b = await bot(tmp_path)
    make_set(b.root, [("old", BEFORE, "cat")], camera="front_door")  # replaced camera only
    try:
        await b.service.handle_update(command("/label"))
        await settle(b)
        assert b.fake.last("sendMessage").params["text"] == "🏷 Размечать нечего: черновиков нет."
        before = len(b.fake.calls)
        await b.service.handle_update(command("/label", chat=9999))
        stranger = {"update_id": 40, "callback_query": {
            "id": "s", "from": {"id": 9999}, "data": "l:0:old:ok",
            "message": {"message_id": 5, "chat": {"id": 9999}}}}  # fmt: skip
        await b.service.handle_update(stranger)
        await settle(b)
        assert b.fake.calls[before:] == []  # strangers get no answer at all
        entry = load_dataset(b.root).labels.entries[0]
        assert entry.status == "draft"
    finally:
        await b.service.api.aclose()
        await b.db.close()


async def test_the_daily_offer_comes_once_in_the_evening_and_never_at_night(
    tmp_path: Path,
) -> None:
    b = await bot(tmp_path, review={"offer": 3, "offer_at": "19:00"})
    make_set(b.root, [(f"n{i}", AFTER + timedelta(minutes=i), "cat") for i in range(5)],
             camera="front_door")  # fmt: skip
    review = b.service.review
    try:
        b.clock[0] = datetime(2026, 11, 21, 3, 30).timestamp()
        assert await review.offer() == 0
        b.clock[0] = datetime(2026, 11, 21, 18, 59).timestamp()
        assert await review.offer() == 0
        b.clock[0] = datetime(2026, 11, 21, 19, 4).timestamp()
        assert await review.offer() == 1
        offer = b.fake.last("sendMessage")
        assert offer.params["text"] == "🏷 Ждут разметки 5 роликов. Посмотрим 3?"
        assert offer.params["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "lg:3"
        assert offer.params["message_thread_id"] == 11  # the alerts topic
        b.clock[0] = datetime(2026, 11, 21, 20, 0).timestamp()
        assert await review.offer() == 0  # once a day
        b.clock[0] = datetime(2026, 11, 22, 21, 30).timestamp()
        assert await review.offer() == 0  # the window is two hours
    finally:
        await b.service.api.aclose()
        await b.db.close()


def test_review_settings_refuse_night_offers_and_long_clips(tmp_path: Path) -> None:
    from test_telegram import make_config

    config = make_config(tmp_path)
    tg = config.notifications.telegram
    assert tg is not None and tg.review.batch == 10 and tg.review.offer == 0
    for bad in ({"offer_at": "07:30"}, {"offer_at": "23:00"}, {"clip_max": "40s"}):
        with pytest.raises(ValueError, match="review"):
            make_config(tmp_path, review=bad)
    assert isinstance(make_config(tmp_path, review={"offer_at": "09:00"}), VidetteConfig)


@needs_ffmpeg
async def test_a_review_clip_is_small_upright_h264(tmp_path: Path) -> None:
    from vidette.ffmpeg import remux_mp4

    plain = await make_video(tmp_path / "plain.mp4", 4, "1280x720")
    turned = tmp_path / "turned.mp4"
    await remux_mp4(plain, turned, hevc=False, rotation=270)  # a camera mounted sideways
    made = await small_excerpt(turned, tmp_path / "out", name="t", row=None, pad=4,
                               longest=15)  # fmt: skip
    info = await probe(made.path)
    assert info.codec == "h264" and (made.width, made.height) == (720, 1280)
    assert (made.start, made.end) == (0.0, made.of)  # short: the whole clip


def test_eval_scores_only_the_cameras_asked_for(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_set(tmp_path / "porch", [
        ("a", BEFORE, "passer_by"), ("b", AFTER, "cat"), ("c", AFTER, "passer_by"),
    ])  # fmt: skip
    for entry_id in ("a", "b", "c"):
        answer(root, entry_id, "ok")
    capsys.readouterr()
    assert main(["eval", str(root), "--judge", "always", "--json", "--quality", "good"]) == 0
    assert json.loads(capsys.readouterr().out)["dataset"]["entries_scored"] == 2
    assert main(["eval", str(root), "--judge", "always", "--json", "--device", "eufy"]) == 0
    assert json.loads(capsys.readouterr().out)["dataset"]["entries_scored"] == 1
    assert main(["eval", str(root), "--judge", "always", "--quality", "weak"]) == 0
    assert "[quality weak]" in capsys.readouterr().out
