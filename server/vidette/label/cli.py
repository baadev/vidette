"""`vidette label draft | queue | devices | apply | sheets`: machine drafts, the review
queue, the cameras behind a dataset, review by number.

    vidette label draft   ~/vidette-data/front-door   # new clips → draft entries
    vidette label queue   ~/vidette-data/*            # what /label in the bot would show
    vidette label devices ~/vidette-data/porch        # what recorded each camera, counts
    vidette label devices ~/vidette-data/porch --camera porch --vendor reolink \
        --model RLC-510A --since 2026-01-15T10:00     # a camera swapped for another
    vidette label apply   ~/vidette-data/front-door "3 ok, 5 courier, 7 alert, rest ok"
    vidette label sheets  ~/vidette-data/front-door   # contact sheets, for review off the bot

Drafts are reviewed one clip at a time in the Telegram bot (/label) by default; contact
sheets stay for setups without the bot. Docs: docs/label.md.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from vidette.core.config import ConfigError, VlmBackend
from vidette.eval.dataset import (
    LABELS_FILE,
    UNLABELLED,
    VIDEO_SUFFIXES,
    Dataset,
    DatasetError,
    Entry,
    load_dataset,
)
from vidette.eval.devices import (
    QUALITIES,
    DeviceFilter,
    DevicePeriod,
    aware,
    render_devices,
)
from vidette.ffmpeg import MediaToolError
from vidette.label import labels_file
from vidette.label.apply import apply_reply, pending
from vidette.label.drafting import UNCLEAR, DraftError, draft_label, first_policy_alert
from vidette.label.entries import clip_entry, new_clips, watched_hours
from vidette.label.queue import queue
from vidette.label.review import ReviewError
from vidette.label.sheet import SheetItem, render_sheet, sheet_faces
from vidette.people.check import PeopleCheck
from vidette.people.engine import EngineUnavailableError, FaceEngine
from vidette.people.models import ModelError
from vidette.people.setup import check_for, engine_for, store_for
from vidette.people.sidecar import crops_for, load_report, save_report
from vidette.people.store import PeopleStore, StoreError
from vidette.vlm.budget import FileLedger, default_ledger_path
from vidette.vlm.client import VisionClient
from vidette.vlm.clients import make_client
from vidette.vlm.endpoint import VlmUnavailableError, endpoint_for
from vidette.vlm.setup import chosen_backend, cli_config

REVIEW_DIR = "review"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="label_command", required=True)
    draft = actions.add_parser(
        "draft",
        help="draft entries for new clips with a VLM (review them with /label in the bot)",
        description="Every clip under DATASET/clips without an entry becomes a numbered "
        "entry in labels.yaml with status: draft and the model's proposal (scenario, "
        "alert/silent, one line, confidence). Drafts are not ground truth until reviewed.",
    )
    draft.add_argument("dataset", type=Path)
    draft.add_argument(
        "--backend",
        choices=["local", "cloud"],
        default=None,
        help="default: the System page's choice, then the config, then local",
    )
    draft.add_argument(
        "--config",
        type=Path,
        default=None,
        help="default $VIDETTE_CONFIG, then ~/.config/vidette/vidette.yaml",
    )
    draft.add_argument("--limit", type=int, default=50, help="at most this many clips per run")
    draft.add_argument("--sheets", action="store_true",
                       help="also draw contact sheets of the new drafts (review off the bot)")
    draft.add_argument("--per-sheet", type=int, default=8, choices=range(8, 13),
                       metavar="8-12", help="clips per contact sheet")  # fmt: skip
    draft.add_argument("--no-vlm", action="store_true",
                       help="add numbered entries without drafts (label them by hand)")  # fmt: skip
    draft.add_argument("--people", action=argparse.BooleanOptionalAction, default=None,
                       help="check each clip for known people first and tell the model "
                       "who was recognized (default: people.enabled in the config)")  # fmt: skip

    waiting = actions.add_parser(
        "queue",
        help="the drafts waiting for review, newest first, as the bot's /label offers them",
        description="Entries waiting for review in the datasets given, newest first, with "
        "the camera that recorded them (labels.yaml devices:). Clips of replaced cameras are "
        "left out unless --replaced.",
    )
    waiting.add_argument("dataset", type=Path, nargs="+")
    _filter_arguments(waiting)
    waiting.add_argument("--replaced", action="store_true",
                         help="also clips of cameras that were replaced")  # fmt: skip

    devices = actions.add_parser(
        "devices",
        help="what recorded each camera of a dataset; add a period when a camera is swapped",
        description="Without --vendor: the dataset's declared devices and how many entries, "
        "drafts and reviewed labels each has. With --vendor: a new period for --camera from "
        "--since (now by default); the camera's open period ends there.",
    )
    devices.add_argument("dataset", type=Path, nargs="+")
    devices.add_argument("--camera", help="the camera name (default: the dataset's only one)")
    devices.add_argument("--vendor", help="eufy, reolink, hikvision, … (lower case)")
    devices.add_argument("--model", help="e.g. RLC-510A")
    devices.add_argument("--quality", choices=["weak", "good"], help="default: by vendor")
    devices.add_argument("--since", help="ISO time with offset (default: now)")
    devices.add_argument("--replaced", action="store_true",
                         help="this hardware is about to be replaced: keep, do not review")

    sheets = actions.add_parser(
        "sheets", help="draw contact sheets for pending entries (review off the bot)"
    )
    sheets.add_argument("dataset", type=Path)
    sheets.add_argument("--per-sheet", type=int, default=8, choices=range(8, 13), metavar="8-12")

    apply = actions.add_parser(
        "apply",
        help="apply a review reply: '3 ok, 5 courier, 7 alert, rest ok'",
        description="Corrections by review number. Words: ok (accept the draft), a "
        "scenario or alias (set it), alert / silent (accept or pick the only fitting "
        "scenario), ? (leave unlabelled), rest ok (accept every other draft). Russian "
        "works too: 'курьер', 'тревога', 'остальные ок'. Nothing is written unless the "
        "whole reply makes sense.",
    )
    apply.add_argument("dataset", type=Path)
    apply.add_argument("reply", help="the reply text, or - to read it from stdin")
    apply.add_argument("--dry-run", action="store_true", help="show the changes, write nothing")
    apply.add_argument("--config", type=Path, default=None,
                       help="config with people.dir, for face answers ('5 Robin')")  # fmt: skip



def _filter_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--quality", action="append", choices=QUALITIES, default=[],
                        help="only clips from cameras of this picture quality (repeatable)")
    parser.add_argument("--device", action="append", default=[], metavar="VENDOR|MODEL",
                        help="only clips from this vendor or model (repeatable)")  # fmt: skip


def run(args: argparse.Namespace) -> int:
    if args.label_command in ("queue", "devices"):
        roots = [Path(d).expanduser().resolve() for d in args.dataset]
        missing = [str(r) for r in roots if not r.is_dir()]
        if missing:
            print(f"error: not a directory: {', '.join(missing)}", file=sys.stderr)
            return 2
        try:
            if args.label_command == "queue":
                return _queue(roots, args)
            return _devices(roots, args)
        except (DatasetError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    root = Path(args.dataset).expanduser().resolve()
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2
    try:
        if args.label_command == "draft":
            return asyncio.run(_draft(root, args))
        if args.label_command == "sheets":
            dataset = load_dataset(root)
            todo = [e for e in dataset.labels.entries if pending(e)]
            paths = asyncio.run(_sheets(dataset, todo, args.per_sheet))
            _print_sheets(root, paths, len(todo))
            return 0
        return _apply(root, args.reply, dry_run=args.dry_run, config_path=args.config)
    except (
        DatasetError, ConfigError, VlmUnavailableError, MediaToolError, ValueError, StoreError,
    ) as exc:  # fmt: skip
        print(f"error: {exc}", file=sys.stderr)
        return 2


# --- draft ---------------------------------------------------------------------------


@dataclass
class _Totals:
    drafted: int = 0
    without: int = 0
    usd: float | None = 0.0
    latency: float = 0.0


async def _draft(root: Path, args: argparse.Namespace) -> int:
    if not (root / LABELS_FILE).exists():
        labels_file.create(root, observed_hours=watched_hours(root))
        print(f"created {root / LABELS_FILE} (starter vocabulary, policy entry-interest)")
    text = (root / LABELS_FILE).read_text(encoding="utf-8")
    hours = watched_hours(root)
    if hours:
        text, changed = labels_file.set_observed_hours(text, hours)
        if changed:
            labels_file.write_validated(root, text)
            print(f"observed_hours: {hours:.2f} (watched time from vidette collect)")
    dataset = load_dataset(root)
    clips = new_clips(dataset)
    if not clips:
        print("no new clips: every clip under clips/ already has an entry")
        return 0
    clips = clips[: max(0, args.limit)]
    next_number = max((e.number or 0 for e in dataset.labels.entries), default=0) + 1
    ids = {entry.id for entry in dataset.labels.entries}

    client: VisionClient | None = None
    judge_name = ""
    people = _people_check(args)
    if not args.no_vlm:
        config, source = cli_config(args.config)
        backend = chosen_backend(config, args.backend)
        endpoint = endpoint_for(config, backend)
        client = make_client(endpoint, ledger=FileLedger(default_ledger_path()))
        judge_name = f"vlm-{backend.value}"
        where = "built-in defaults" if source is None else str(source)
        print(f"drafting with {judge_name}: {endpoint.model} at {endpoint.host} ({where})")
        print(f"  {endpoint.privacy}")
        if backend is VlmBackend.cloud and not endpoint.prices.is_set:
            print("  cost: unknown (no prices configured for the cloud backend)")

    totals = _Totals()
    blocks: list[str] = []
    added: list[Entry] = []
    frames = 4
    try:
        for clip in clips:
            entry = clip_entry(root, clip, next_number)
            if entry.id in ids:
                print(f"  skip {clip.name}: entry id {entry.id} already exists")
                continue
            ids.add(entry.id)
            next_number += 1
            case = dataset.case(entry)
            if people is not None:
                try:
                    report = await people.check(case, crops_for(clip))
                except (MediaToolError, OSError, StoreError) as exc:
                    print(f"  #{entry.number} {entry.id}: no face check ({exc})")
                else:
                    save_report(clip, report)
                    case = replace(case, people=report)
                    print(f"  #{entry.number} {entry.id}: faces: {report.summary()}")
            if client is not None:
                try:
                    result = await draft_label(
                        client, dataset.labels, case, frames=frames, judge_name=judge_name,
                    )  # fmt: skip
                except DraftError as exc:
                    print(f"  #{entry.number} {entry.id}: no draft ({exc})")
                    if exc.fatal:
                        print("  stopping drafts for this run; the rest get numbers only")
                        await client.aclose()
                        client = None
                else:
                    scenario = result.draft.scenario
                    entry = entry.model_copy(
                        update={
                            "scenario": scenario if scenario != UNCLEAR else UNLABELLED,
                            "status": "draft",
                            "draft": result.draft,
                        }
                    )
                    totals.drafted += 1
                    totals.latency += result.latency_s
                    if result.cost_usd is None or totals.usd is None:
                        totals.usd = None
                    else:
                        totals.usd += result.cost_usd
                    alert = {True: "ALERT", False: "silent", None: "?"}[result.draft.alert]
                    print(
                        f"  #{entry.number} {entry.id}: {scenario} ({alert}, "
                        f"{(result.draft.confidence or 0) * 100:.0f}%) "
                        f"{result.draft.description or ''}"
                    )
            if entry.draft is None:
                totals.without += 1
            blocks.append(labels_file.render_entry(labels_file.entry_dict(entry)))
            added.append(entry)
    finally:
        if client is not None:
            await client.aclose()

    if not blocks:
        return 0
    text = (root / LABELS_FILE).read_text(encoding="utf-8")
    labels_file.write_validated(root, labels_file.append_entries(text, blocks))
    first, last = added[0].number, added[-1].number
    print(
        f"added {len(added)} entries (#{first}-#{last}) to {LABELS_FILE}: "
        f"{totals.drafted} drafted, {totals.without} without a draft"
    )
    if totals.drafted:
        cost = "unknown" if totals.usd is None else f"${totals.usd:.4f}"
        print(f"  VLM: {cost}, {totals.latency / totals.drafted:.1f} s per clip on average")
    if not args.sheets:
        print("review them in the bot with /label, or on contact sheets: "
              f"vidette label sheets {root}")  # fmt: skip
        return 0
    dataset = load_dataset(root)
    numbers = {entry.number for entry in added}
    fresh = [e for e in dataset.labels.entries if e.number in numbers]
    paths = await _sheets(dataset, fresh, args.per_sheet)
    _print_sheets(root, paths, len(fresh))
    return 0


# --- queue and devices -----------------------------------------------------------------


def _queue(roots: list[Path], args: argparse.Namespace) -> int:
    wanted = DeviceFilter.of(args.quality, args.device, retired=args.replaced)
    items = queue(roots, wanted)
    if not items:
        print(f"nothing waits for review ({wanted.describe()})")
        return 0
    counts: dict[str, int] = {}
    for item in items:
        counts[item.root.name] = counts.get(item.root.name, 0) + 1
    by_set = ", ".join(f"{name} {count}" for name, count in counts.items())
    print(f"{len(items)} waiting ({wanted.describe()}): {by_set}")
    for item in items:
        when = "-" if item.at is None else item.at.astimezone().strftime("%Y-%m-%d %H:%M")
        device = "device ?" if item.device is None else (
            f"{item.device.name} ({item.device.quality})"
        )  # fmt: skip
        guess = item.proposal or "no guess"
        print(f"  {item.root.name} #{item.number} {item.entry_id}  {when}  {device}  {guess}")
    return 0


def _devices(roots: list[Path], args: argparse.Namespace) -> int:
    if args.vendor:
        if len(roots) != 1:
            raise ValueError("--vendor changes one dataset at a time")
        return _add_device(roots[0], args)
    for root in roots:
        dataset = load_dataset(root)
        print(f"{root.name}:")
        declared = dataset.labels.devices
        if not declared:
            print("  no devices declared (every entry counts as quality unknown)")
        for camera, periods in declared.items():
            for period in periods:
                span = f"{_when(period.since)} → {_when(period.until) if period.until else 'now'}"
                state = "replaced" if period.retired else "in use"
                name = f"{period.vendor} {period.model or ''}".strip()
                print(f"  {camera}: {name}, quality {period.picture}, {state}, {span}")
        tally: dict[str, list[int]] = {}
        for entry in dataset.labels.entries:
            device = dataset.device(entry)
            key = "undeclared" if device is None else (
                f"{entry.camera} {device.name} ({device.quality}"
                f"{', replaced' if device.retired else ''})"
            )  # fmt: skip
            row = tally.setdefault(key, [0, 0, 0])
            row[0] += 1
            row[1] += entry.status == "draft" or (
                entry.status is None and entry.scenario == UNLABELLED
            )
            row[2] += entry.status == "reviewed"
        for key, (total, drafts, reviewed) in tally.items():
            print(f"  {key}: {total} entries, {drafts} waiting, {reviewed} reviewed")
    return 0


def _when(at: datetime | None) -> str:
    return "start" if at is None else at.isoformat(timespec="minutes")


def _add_device(root: Path, args: argparse.Namespace) -> int:
    dataset = load_dataset(root)
    cameras = {entry.camera for entry in dataset.labels.entries} | set(dataset.labels.devices)
    camera = args.camera or (next(iter(cameras)) if len(cameras) == 1 else None)
    if camera is None:
        raise ValueError(f"name the camera with --camera ({', '.join(sorted(cameras))})")
    since = datetime.fromisoformat(args.since) if args.since else datetime.now().astimezone()
    if since.tzinfo is None:
        since = since.astimezone()  # a time without an offset is local time here
    since = since.replace(microsecond=0)
    devices = {cam: list(periods) for cam, periods in dataset.labels.devices.items()}
    periods = devices.setdefault(camera, [])
    closed = []
    for index, period in enumerate(periods):
        if period.until is None and (period.since is None or aware(period.since) < since):
            periods[index] = period.model_copy(update={"until": since})
            closed.append(period.vendor)
    period = DevicePeriod(
        vendor=args.vendor.lower(), model=args.model, quality=args.quality,
        since=since if periods else None, replaced=args.replaced,
    )  # fmt: skip
    periods.append(period)
    text = (root / LABELS_FILE).read_text(encoding="utf-8")
    labels_file.write_validated(root, labels_file.set_devices(text, render_devices(devices)))
    ended = f"; {', '.join(closed)} ends there" if closed else ""
    print(f"{root.name}: {camera} is {' '.join(filter(None, [args.vendor, args.model]))} from "
          f"{_when(since if len(periods) > 1 else None)}{ended}")  # fmt: skip
    return 0


def _people_check(args: argparse.Namespace) -> PeopleCheck | None:
    """The face check for `label draft`, or None (off, or not available: said once)."""
    config, _source = cli_config(args.config)
    wanted = config.people.enabled if args.people is None else args.people
    if not wanted:
        return None
    try:
        check = check_for(config.people, download=True)
    except (StoreError, ModelError, EngineUnavailableError) as exc:
        print(f"known people: off for this run ({exc})")
        return None
    enrolled = check.store.people()
    if not enrolled:
        print(f"known people: nobody enrolled in {check.store.root}; skipping face checks")
        return None
    print(f"known people: checking faces for {', '.join(p.name for p in enrolled)} "
          "(on this machine; the model hears only names it recognized)")  # fmt: skip
    return check


# --- sheets --------------------------------------------------------------------------


def _sheet_item(dataset: Dataset, entry: Entry) -> SheetItem:
    assert entry.number is not None
    draft = entry.draft
    proposal = None if draft is None else draft.scenario
    alert = None if draft is None else first_policy_alert(dataset.labels, draft.scenario)
    clip = next(
        (dataset.root / m for m in entry.media if Path(m).suffix.lower() in VIDEO_SUFFIXES),
        None,
    )
    report = None if clip is None else load_report(clip)
    return SheetItem(
        number=entry.number,
        entry_id=entry.id,
        case=dataset.case(entry),
        proposal=proposal,
        alert=alert,
        confidence=None if draft is None else draft.confidence,
        description=None if draft is None else draft.description,
        at=entry.at,
        duration_s=entry.duration_s,
        camera=entry.camera,
        faces=None if report is None else sheet_faces(report),
    )


async def _sheets(dataset: Dataset, entries: list[Entry], per_sheet: int) -> list[Path]:
    review = dataset.root / REVIEW_DIR
    review.mkdir(exist_ok=True)
    ordered = sorted(entries, key=lambda e: e.number or 0)
    paths: list[Path] = []
    for start in range(0, len(ordered), per_sheet):
        chunk = ordered[start : start + per_sheet]
        first, last = chunk[0].number or 0, chunk[-1].number or 0
        title = f"{dataset.labels.name}  #{first}-#{last}  {datetime.now():%d.%m %H:%M}"
        png = await render_sheet([_sheet_item(dataset, e) for e in chunk], title=title)
        path = review / f"sheet-{first:04d}-{last:04d}.png"
        path.write_bytes(png)
        paths.append(path)
    return paths


def _print_sheets(root: Path, paths: list[Path], count: int) -> None:
    if not paths:
        print("nothing to review")
        return
    print(f"{count} entries to review on {len(paths)} contact sheet(s):")
    for path in paths:
        print(f"  {path}")
    print(f'reply with: vidette label apply {root} "3 ok, 5 courier, 7 alert, rest ok"')


# --- apply ---------------------------------------------------------------------------


def _people_store(config_path: Path | None) -> PeopleStore | None:
    config, _source = cli_config(config_path)
    try:
        store = store_for(config.people)
    except StoreError:
        return None
    return store if store.people() else None


def _apply(root: Path, reply: str, *, dry_run: bool, config_path: Path | None = None) -> int:
    if reply == "-":
        reply = sys.stdin.read()

    def engine() -> FaceEngine:
        config, _source = cli_config(config_path)
        return engine_for(config.people, download=True)

    try:
        applied = apply_reply(
            root, reply, store=_people_store(config_path), engine=engine, dry_run=dry_run
        )
    except ReviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for line in applied.lines:
        print(f"  {line}")
    if not applied.changes:
        if not applied.lines:
            print("nothing to change")
        return 0
    if dry_run:
        print("dry run: nothing written")
        return 0
    print(
        f"{len(applied.changes)} entries reviewed; {applied.scored} scored now, "
        f"{applied.waiting} still waiting for review"
    )
    return 0
