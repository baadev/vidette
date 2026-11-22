"""What reaches the people an alert goes to (18.11 regressions): never an internal error, a
tool transcript or a link to this machine; an answer to any alert becomes a label; the
whole clip an early alert promised always arrives."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from test_telegram import alert, bot, callback, event

from vidette.label.feedback import labelled_clip
from vidette.telegram import i18n
from vidette.telegram import text as say
from vidette.telegram.links import public_base, reachable
from vidette.telegram.routing import said, unsure_words

NETWORK = (
    "network: cannot reach 127.0.0.1:18080: Server disconnected without sending a response."
    " (is Ollama running? `ollama serve`)"
)
AT = datetime(2026, 11, 18, 22, 17, 30).timestamp()

# --- 1. a linked event's error never reaches an alert -------------------------------------


def test_an_abstaining_verdict_says_nothing_a_person_reads() -> None:
    assert said({"abstained": True, "rationale": NETWORK}) is None
    assert said({}) is None and said(None) is None
    assert said({"abstained": False, "rationale": " Человек у калитки. "}) == "Человек у калитки."
    unsure = {"abstained": True, "rationale": "unsure: в кадре темно"}
    assert unsure_words(unsure) == "в кадре темно", "the model's own words may be shown"
    note = "unsure: named door_or_gate_attempt but pointed at no frame that shows it; у двери"
    assert unsure_words({"abstained": True, "rationale": note}) == "у двери"
    assert unsure_words({"abstained": True, "rationale": NETWORK}) is None
    fallback = "unsure: the frames do not show enough"
    assert unsure_words({"abstained": True, "rationale": fallback}) is None


def test_a_linked_event_without_a_verdict_is_only_its_camera_and_time() -> None:
    i18n.use("ru")
    try:

        def lines(state: str, rationale: str | None, label: str | None = None) -> list[str]:
            link = {
                "event_id": "e2", "camera": "street", "at": AT, "gap_s": -20.0,
                "evidence": "time", "state": state, "rationale": rationale, "label": label,
                "approximate": True,
            }  # fmt: skip
            return say.incident_lines(
                {"role": "alert", "links": [link]},
                camera_name=lambda _c: "Улица",
                titles=lambda label: "прохожие" if label else "",
                now=AT, brief=True,
            )  # fmt: skip

        # stored before the fix: the abstain reason sits on a link to an undecided event
        plain = "🔗 Примерно тогда же кто-то был: Улица, около 22:17"
        assert lines("observed", NETWORK) == [plain]
        assert lines("observed", None) == [plain]
        judged = lines("dismissed", "Прохожий идёт мимо.", "passer_by")
        assert judged == [f"{plain}: Прохожий идёт мимо"]
        assert "тот же" not in plain, "a link by time never says it is the same person"
    finally:
        i18n.use("en")


async def test_an_alert_with_an_unreachable_judge_says_so_plainly(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    summary = f"no verdict: {NETWORK}"
    event_id = await event(b, "20261118-221751", state="confirmed", summary=summary)
    row = await b.db.get_event(event_id)
    assert row is not None and row.intent is not None
    verdict = dict(row.intent["verdicts"][0], abstained=True, rationale=NETWORK)
    linked = {
        "role": "alert",
        "links": [{"event_id": "e2", "camera": "front_door", "at": row.started_at + 5,
                   "gap_s": 5.0, "evidence": "time", "state": "observed",
                   "rationale": NETWORK, "label": None}],
    }  # fmt: skip
    await b.db.update_event(event_id, intent=dict(row.intent, verdicts=[verdict], incident=linked))
    await alert(b, event_id)
    text = b.fake.all("sendMessage")[0].params["text"]
    assert "Вердикта нет: судья недоступен" in text
    for leak in ("cannot reach", "127.0.0.1", "Ollama", "network:", "Server disconnected"):
        assert leak not in text, leak
    await b.db.close()


# --- 2. an answer to any alert becomes a label --------------------------------------------


async def test_an_answer_to_an_early_alert_labels_the_whole_clip(tmp_path: Path) -> None:
    b = await bot(tmp_path)
    clip_id = "20261118-221751"
    event_id = await event(b, clip_id, extra={"phase": "early"})
    whole = b.root / "clips" / f"{clip_id}.mp4"
    early = b.root / ".early" / f"{clip_id}.mp4"
    early.parent.mkdir(parents=True, exist_ok=True)
    early.write_bytes(whole.read_bytes())
    assert labelled_clip(early) == whole and labelled_clip(whole) == whole
    await b.db.update_event(event_id, clip_path=str(early))
    [row] = await alert(b, event_id)
    await b.service.handle_update(callback(b, row, "ok"))
    [entry] = yaml.safe_load((b.root / "labels.yaml").read_text())["entries"]
    assert entry["id"] == clip_id and entry["media"][0] == f"clips/{clip_id}.mp4"
    assert entry["status"] == "reviewed"
    assert "датасет" not in b.fake.last("editMessageText").params["text"]
    await b.db.close()


async def test_an_answer_before_the_whole_clip_exists_is_labelled_when_it_arrives(
    tmp_path: Path,
) -> None:
    b = await bot(tmp_path)
    clip_id = "20261118-221751"
    event_id = await event(b, clip_id, extra={"phase": "early"})
    whole = b.root / "clips" / f"{clip_id}.mp4"
    early = b.root / ".early" / f"{clip_id}.mp4"
    early.parent.mkdir(parents=True, exist_ok=True)
    whole.rename(early)  # still being recorded: only the first seconds exist
    await b.db.update_event(event_id, clip_path=str(early))
    [sent] = await alert(b, event_id)
    await b.service.handle_update(callback(b, sent, "ok"))
    message = await b.db.get_telegram_message(sent.id)
    assert message is not None and message.data.get("label_pending") is True
    assert not message.data.get("problem")
    text = b.fake.last("editMessageText").params["text"]
    assert "не попал" not in text and "dataset" not in text, "nothing to apologise for yet"

    early.with_name("tmp").write_bytes(early.read_bytes())
    early.with_name("tmp").rename(whole)  # the clip is closed
    row = await b.db.get_event(event_id)
    assert row is not None and row.intent is not None
    await b.db.update_event(event_id, clip_path=str(whole), intent=dict(row.intent, phase="final"))
    row = await b.db.get_event(event_id)
    assert row is not None
    await b.service.refresh_event(row)
    [entry] = yaml.safe_load((b.root / "labels.yaml").read_text())["entries"]
    assert entry["media"][0] == f"clips/{clip_id}.mp4" and entry["status"] == "reviewed"
    message = await b.db.get_telegram_message(sent.id)
    assert message is not None and "label_pending" not in message.data
    assert message.data.get("label_prev") is not None, "and it can be taken back"
    await b.db.close()


async def test_a_clip_outside_a_dataset_keeps_the_rating_and_says_it_humanly(
    tmp_path: Path,
) -> None:
    b = await bot(tmp_path)
    event_id = await event(b, "20261118-221751")
    elsewhere = tmp_path / "media" / "incident" / "20261118-221751.mp4"
    elsewhere.parent.mkdir(parents=True, exist_ok=True)
    elsewhere.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    await b.db.update_event(event_id, clip_path=str(elsewhere))
    [row] = await alert(b, event_id)
    await b.service.handle_update(callback(b, row, "ok"))
    text = b.fake.last("editMessageText").params["text"]
    assert "Оценку сохранил, но в обучающий набор этот ролик не попал." in text
    assert "dataset" not in text and ".mp4" not in text and "clips/" not in text
    reviewed = await b.db.get_event(event_id)
    assert reviewed is not None and reviewed.feedback == "up", "the rating itself is kept"
    await b.db.close()


# --- 4. no link to this machine ----------------------------------------------------------


def test_links_only_to_an_address_a_phone_can_open() -> None:
    for local in ("http://127.0.0.1:8642", "http://localhost:8642", "http://0.0.0.0:8642",
                  "http://10.0.20.5:8642", "http://192.0.2.10", "http://[::1]:8642",
                  "http://[fe80::1]/", "http://camera-box.local:8642", "http://nas:8642",
                  None, ""):  # fmt: skip
        assert not reachable(local), local
    for public in ("https://cams.example.org", "http://1.1.1.1:8642",
                   "http://box.tail0000.ts.net:8642"):  # fmt: skip
        assert reachable(public), public
    assert public_base("http://127.0.0.1:8642", None) is None
    assert public_base(None, "https://cams.example.org/") == "https://cams.example.org"


async def test_a_big_clip_without_a_public_address_goes_as_a_file(tmp_path: Path) -> None:
    b = await bot(tmp_path, max_video_mb=0.000001)
    b.config.server.base_url = "http://127.0.0.1:8642"
    event_id = await event(b, "20261118-221751")
    await alert(b, event_id)
    sent = [*b.fake.all("sendMessage"), *b.fake.all("editMessageText")]
    for call in sent:
        assert "127.0.0.1" not in str(call.params.get("text")), "no link to this machine"
    group = b.fake.last("sendMediaGroup")
    assert any(m["type"] == "video" for m in json.loads(group.params["media"])), "the clip"
    await b.db.close()


async def test_a_big_clip_is_linked_only_from_a_public_address(tmp_path: Path) -> None:
    b = await bot(tmp_path, max_video_mb=0.000001, clip_url="https://cams.example.org")
    event_id = await event(b, "20261118-221751")
    await alert(b, event_id)
    texts = [str(c.params.get("text")) for c in b.fake.all("editMessageText")]
    assert any("https://cams.example.org/api/v1/events/" in text for text in texts)
    await b.db.close()


async def test_a_clip_over_telegrams_limit_without_a_link_goes_encoded_again(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Owner TG 8371: «Весь ролик 56 МБ, больше лимита» and nothing to open. Without a
    link a phone can open, a clip over Telegram's limit is encoded again to fit and sent;
    with such a link it is still linked."""
    from vidette.telegram import service as svc

    calls: list[Path] = []

    async def fake_fit(video: Path, max_mb: float, duration: float) -> None:
        calls.append(video)
        video.write_bytes(b"fitted")  # «encoded again»

    async def fake_probe(path: Path) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(duration_s=48.0)

    monkeypatch.setattr(svc, "UPLOAD_MAX_MB", 0.00001)
    monkeypatch.setattr(svc, "fit", fake_fit)
    monkeypatch.setattr(svc, "probe", fake_probe)
    b = await bot(tmp_path, max_video_mb=0.000001)
    b.config.server.base_url = "http://127.0.0.1:8642"  # no address a phone can open
    event_id = await event(b, "20261118-221751")
    row = await b.db.get_event(event_id)
    assert row is not None and row.clip_path
    clip = Path(row.clip_path)
    recorded = clip.read_bytes()
    fitted = await b.service._sendable(clip, event_id, None)
    assert fitted is not None and fitted != clip and fitted.name.endswith("-fit.mp4")
    assert calls == [fitted] and fitted.read_bytes() == b"fitted"
    assert clip.read_bytes() == recorded, "the recording itself is untouched"
    again = await b.service._sendable(clip, event_id, None)
    assert again == fitted and len(calls) == 1, "encoded once per clip"
    assert await b.service._sendable(clip, event_id, "https://cams.example.org/x") is None
    await b.db.close()
