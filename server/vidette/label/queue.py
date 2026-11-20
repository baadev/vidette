"""The review queue: drafts waiting for a person, one clip at a time (docs/label.md).

What waits is what a contact sheet would have shown (`apply.pending`: a numbered entry
that is a model's draft or was never labelled), from every dataset given, newest first,
filtered by the device that recorded it (`vidette.eval.devices`): by default clips of
replaced cameras are not offered, they stay in the set as they are.

An answer goes through the same code as a reply to a contact sheet (`apply_reply`, "N
ok", "N courier", "N ?"), so `vidette eval` reads it exactly as it read sheet replies; a
correction of an answer (`again`) is the same edit as `vidette label apply`.
Writes take the same lock as the Telegram alert buttons (`feedback.py`): one
`labels.yaml` edit at a time in this process.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from vidette.eval.dataset import (
    LABELS_FILE,
    UNLABELLED,
    VIDEO_SUFFIXES,
    Dataset,
    DatasetError,
    Entry,
    Labels,
    load_dataset,
)
from vidette.eval.devices import Device, DeviceFilter
from vidette.label import feedback
from vidette.label.apply import apply_reply, pending
from vidette.label.review import ACCEPT, SKIP, ReviewError, _classify, _normalize, vocabulary

logger = logging.getLogger(__name__)

OK = "ok"  # the draft is right
DONT_KNOW = "?"  # looked at it, cannot tell: reviewed, not scored


@dataclass(frozen=True)
class QueueItem:
    root: Path  # the dataset
    entry_id: str
    number: int
    camera: str
    at: datetime | None
    clip: Path | None  # the video, when the entry has one on disk
    proposal: str | None  # the draft's scenario when the vocabulary knows it
    confidence: float | None
    description: str | None  # the model's one line about the clip
    device: Device | None


def _moment(at: datetime | None) -> float:
    if at is None:
        return 0.0
    return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)).timestamp()


def _item(dataset: Dataset, entry: Entry) -> QueueItem:
    assert entry.number is not None
    root = dataset.root
    video = next((root / m for m in entry.media if Path(m).suffix.lower() in VIDEO_SUFFIXES), None)
    draft = entry.draft
    proposal = draft.scenario if draft is not None else None
    return QueueItem(
        root=root,
        entry_id=entry.id,
        number=entry.number,
        camera=entry.camera,
        at=entry.at,
        clip=video if video is not None and video.is_file() else None,
        proposal=proposal if proposal in dataset.labels.scenarios else None,
        confidence=None if draft is None else draft.confidence,
        description=None if draft is None else draft.description,
        device=dataset.device(entry),
    )


def queue(roots: Iterable[Path], wanted: DeviceFilter | None = None) -> list[QueueItem]:
    """Every entry waiting for review in `roots`, newest first, that `wanted` admits
    (default: any device but replaced ones). A dataset that cannot be read is skipped
    and logged: one broken set must not hide the others."""
    wanted = wanted or DeviceFilter(retired=False)
    items: list[QueueItem] = []
    for root in roots:
        if not (root / LABELS_FILE).is_file():
            continue
        try:
            dataset = load_dataset(root)
        except DatasetError as exc:
            logger.warning("review queue: %s skipped: %s", root, exc)
            continue
        for entry in dataset.labels.entries:
            if pending(entry) and entry.number is not None:
                item = _item(dataset, entry)
                if wanted.admits(item.device):
                    items.append(item)
    return sorted(items, key=lambda i: (_moment(i.at), i.root.name, i.number), reverse=True)


def find(root: Path, entry_id: str) -> QueueItem | None:
    """One numbered entry as a queue item, whatever its state (None: no such entry)."""
    try:
        dataset = load_dataset(root)
    except DatasetError:
        return None
    entry = next((e for e in dataset.labels.entries if e.id == entry_id), None)
    return None if entry is None or entry.number is None else _item(dataset, entry)


def state(root: Path, entry_id: str) -> tuple[str, bool] | None:
    """(scenario, still waiting for review) of an entry; None when it is gone."""
    try:
        dataset = load_dataset(root)
    except DatasetError:
        return None
    entry = next((e for e in dataset.labels.entries if e.id == entry_id), None)
    return None if entry is None else (entry.scenario, pending(entry))


@dataclass(frozen=True)
class Answered:
    scenario: str  # the entry's truth now ("unlabelled" for "I cannot tell")
    accepted: bool  # the draft was right
    already: bool = False  # it had been answered before: nothing changed


def answer(
    root: Path,
    entry_id: str,
    word: str,
    *,
    scenarios: Mapping[str, str] | None = None,
    note: str | None = None,
    again: bool = False,
) -> Answered:
    """Review one entry: `word` is "ok" (the draft is right), "?" (cannot tell) or a
    scenario. `scenarios` (id → meaning) are added to the vocabulary first when missing,
    with `other`, as the alert buttons do. An entry answered meanwhile is left as it is
    (`already`), unless `again`: a correction, which overwrites the answer exactly as
    `vidette label apply DIR "N word"` would. Blocking; run it in a thread. Raises
    FeedbackError."""
    with feedback.LOCK:
        try:
            if scenarios:
                feedback.ensure_vocabulary(root, dict(scenarios))
            dataset = load_dataset(root)
            entry = next((e for e in dataset.labels.entries if e.id == entry_id), None)
            if entry is None or entry.number is None:
                raise feedback.FeedbackError(f"{entry_id} is not in {root / LABELS_FILE}")
            if not pending(entry) and not again:
                return Answered(entry.scenario, accepted=False, already=True)
            applied = apply_reply(
                root, f"{entry.number} {word}", store=None, engine=lambda: None
            )
            if note:
                feedback.set_fields(root, entry.id, notes=note[:200])
        except feedback.FeedbackError:
            raise
        except ReviewError as exc:
            raise feedback.FeedbackError(str(exc)) from exc
        except Exception as exc:  # a dataset problem must not take the bot down
            raise feedback.FeedbackError(f"{type(exc).__name__}: {exc}"[:300]) from exc
    change = applied.changes[0] if applied.changes else None
    if change is None:
        return Answered(entry.scenario, accepted=False)
    return Answered(change.new, accepted=change.accepted_draft)


def text_answer(
    text: str, labels: Labels, titles: Mapping[str, str] | None = None
) -> tuple[str, str | None]:
    """A short typed answer → (word for `answer`, note). "не знаю" is "?"; a scenario's
    name, alias or title (`titles`: scenario → the policy's short name) is that scenario;
    a sentence with exactly one such word is that scenario, the sentence kept as the
    note; anything else is `other` with the text as the note."""
    said = " ".join(text.split())[:200]
    phrase = _normalize(said).strip(" .!?,")
    if not phrase or phrase in SKIP or _normalize(said) in SKIP:
        return DONT_KNOW, None
    if phrase in ACCEPT:
        return OK, None
    words = vocabulary(labels)
    for scenario, title in (titles or {}).items():
        if scenario in labels.scenarios:
            words.setdefault(_normalize(title), scenario)
    found = _classify(phrase, words)
    if found is not None and found[0] == "set" and found[1]:
        return found[1], None
    hits = {
        hit[1]
        for token in phrase.split()
        if (hit := _classify(token.strip(" .!?,"), words)) is not None
        and hit[0] == "set"
        and hit[1]
    }
    if len(hits) == 1:
        return next(iter(hits)), said
    other = "other" if "other" in labels.scenarios else UNLABELLED
    return (other if other != UNLABELLED else DONT_KNOW), said
