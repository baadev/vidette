"""`vidette telegram chats | check | try | label`: the chat ids to allow, is the bot set
up, one real alert end to end, and a labelling session started from here.

    vidette telegram --env-file …/telegram.env chats       # before the config exists
    vidette telegram check --config ~/.config/vidette/vidette.yaml --env-file …/telegram.env
    vidette telegram try ~/vidette-data/porch/clips/20260115-101500.mp4 --config … \
        --env-file …/telegram.env
    vidette telegram --config … --env-file …/telegram.env label     # what /label does

`chats` reads the updates Telegram holds for the bot (without confirming them) and
prints the chats and topics that wrote to it, for VIDETTE_TELEGRAM_ALLOWED_CHATS; it
needs only the token, so it works before the config does. `check` asks Telegram who the
bot is and prints the chats and topics it will use (counts, never ids or the token).
`try` runs one clip through the live path (event row, face check, the configured judge)
and sends the result as a test alert with buttons to the recipients' alerts topic,
whatever the routing would have done; the note in the message says where it would have
gone. `label` sends the first clip of a review session to the first reviewing chat's
alerts topic, as /label would (docs/label.md, In Telegram). The buttons are answered by
the running `vidette serve`, which shares the database. Docs: docs/telegram.md.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import sys
from pathlib import Path
from typing import Any

from vidette.clipfolder import clip_incident
from vidette.collect.clips import load_meta
from vidette.core.config import ClipFolderConfig, ConfigError, VidetteConfig, VlmBackend
from vidette.core.events import InProcessEventBus
from vidette.core.incidents import Phase, as_payload, incident_topic
from vidette.db import Database
from vidette.envfile import EnvFileError, load_env_file
from vidette.events.intake import EventIntake
from vidette.people.engine import EngineUnavailableError
from vidette.people.models import ModelError
from vidette.people.setup import check_for
from vidette.people.store import StoreError
from vidette.telegram.api import TelegramApi, TelegramError
from vidette.telegram.service import TelegramService
from vidette.verdicts.routed import routed
from vidette.verdicts.vlm import VlmJudge, vlm_judge
from vidette.verdicts.worker import VerdictWorker
from vidette.vlm.budget import MetaLedger
from vidette.vlm.client import VisionClient
from vidette.vlm.clients import make_client
from vidette.vlm.endpoint import BACKEND_META_KEY, effective_backend, endpoint_for, parse_choice
from vidette.vlm.setup import cli_config

TOKEN_VAR = "VIDETTE_TELEGRAM_BOT_TOKEN"
DEFAULT_API_URL = "https://api.telegram.org"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=None, help="vidette config (as serve)")
    parser.add_argument(
        "--env-file",
        type=Path,
        action="append",
        default=[],
        help="KEY=VALUE file with the token and other ${VAR}s (repeatable)",
    )
    actions = parser.add_subparsers(dest="telegram_command", required=True)
    actions.add_parser("check", help="ask Telegram who the bot is; print chats and topics")
    chats = actions.add_parser(
        "chats",
        help="print the ids of the chats and topics that wrote to the bot (setup; needs "
        "only VIDETTE_TELEGRAM_BOT_TOKEN, not the config)",
    )
    chats.add_argument(
        "--api-url", default=DEFAULT_API_URL, help="Bot API base (a self-hosted Bot API server)"
    )
    attempt = actions.add_parser(
        "try", help="judge one clip and send it as a test alert with buttons"
    )
    attempt.add_argument("clip", type=Path, help="a clip in a clip folder (or a dataset)")
    label = actions.add_parser(
        "label", help="start a labelling session in the bot: the first clip goes now"
    )
    label.add_argument("--batch", type=int, default=None, help="clips in the session")


def load_env_files(paths: list[Path]) -> None:
    for path in paths:
        applied, warnings = load_env_file(path.expanduser())
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        if applied:
            print(f"env: {len(applied)} variable(s) from {path}")


def run(args: argparse.Namespace) -> int:
    if args.telegram_command == "chats":
        try:
            load_env_files(args.env_file)
        except EnvFileError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        token = os.environ.get(TOKEN_VAR, "").strip()
        if not token:
            print(f"error: {TOKEN_VAR} is not set: put it in the env file (--env-file)",
                  file=sys.stderr)  # fmt: skip
            return 2
        return asyncio.run(_chats(token, args.api_url))
    try:
        load_env_files(args.env_file)
        config, source = cli_config(args.config)
    except (EnvFileError, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if config.notifications.telegram is None:
        print(f"error: no notifications.telegram in {source or 'the config'}", file=sys.stderr)
        return 2
    if args.telegram_command == "check":
        return asyncio.run(_check(config))
    if args.telegram_command == "label":
        return asyncio.run(_label(config, args.batch))
    return asyncio.run(_try(config, args.clip.expanduser().resolve()))


async def _label(config: VidetteConfig, batch: int | None) -> int:
    db = Database(config.storage.database)
    await db.connect()
    service = TelegramService(config, db, InProcessEventBus(), emit=_noop)
    try:
        review = service.review
        if not review.enabled:
            print("error: labelling in the bot is off (notifications.telegram.review, labels, "
                  "clip_folders)", file=sys.stderr)  # fmt: skip
            return 2
        chat = review.chats()[0]
        count = await review.start(chat, service._thread(chat, "alerts"), size=batch, notify=True)
    except TelegramError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await service.api.aclose()
        await db.close()
    if not count:
        print("nothing to label: the queue is empty (vidette label queue shows it)")
        return 0
    print(f"sent the first of {count} clip(s); `vidette serve` answers the buttons and sends "
          "the next")  # fmt: skip
    return 0


async def _chats(token: str, api_url: str) -> int:
    """The chats and topics in the updates Telegram still holds (up to 24 h), without
    confirming them: a later `vidette serve` still gets these messages."""
    api = TelegramApi(token, base_url=api_url)
    try:
        me = await api.get_me()
        updates = await api.get_updates(None, timeout=0)
    except TelegramError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if exc.code == 409:
            print("another process reads this bot's updates (a running `vidette serve`, or "
                  "a webhook): stop it and run this again", file=sys.stderr)  # fmt: skip
        return 1
    finally:
        await api.aclose()
    print(f"bot      @{me.get('username')}")
    found: dict[int, tuple[str, str, set[int]]] = {}  # chat id → (type, name, topic ids)
    for update in updates:
        message = update.get("message") or (update.get("callback_query") or {}).get("message")
        chat = (message or {}).get("chat") or {}
        if not isinstance(chat.get("id"), int):
            continue
        name = chat.get("title") or chat.get("first_name") or chat.get("username") or ""
        topics = found.setdefault(chat["id"], (str(chat.get("type", "")), name, set()))[2]
        thread = message.get("message_thread_id") if message else None
        if isinstance(thread, int) and message and message.get("is_topic_message"):
            topics.add(thread)
    if not found:
        print("nobody wrote to the bot in the last 24 hours: send it a message from each "
              "chat that should get alerts (in a group, mention the bot), then run this "
              "again")  # fmt: skip
        return 0
    print("chats    that wrote to the bot (id, type, name, topics seen):")
    for chat_id, (kind, name, topics) in found.items():
        seen = ", ".join(str(t) for t in sorted(topics)) or "-"
        print(f"  {chat_id}  {kind}  {name}  topics: {seen}")
    print(f"For the env file: VIDETTE_TELEGRAM_ALLOWED_CHATS={','.join(map(str, found))}")
    return 0


async def _check(config: VidetteConfig) -> int:
    tg = config.notifications.telegram
    assert tg is not None
    api = TelegramApi(tg.token.get_secret_value(), base_url=tg.api_url)
    try:
        me = await api.get_me()
    except TelegramError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await api.aclose()
    print(f"bot      @{me.get('username')}")
    print(f"chats    {len(tg.allowed_chats)} allowed, {len(tg.recipient_chats)} get alerts "
          f"(recipients: {tg.recipients})")  # fmt: skip
    for number, chat in enumerate(tg.allowed_chats, start=1):
        topic = tg.topics.get(chat)
        topics = "no topics" if topic is None else (
            f"alerts topic {'set' if topic.alerts else 'missing'}, "
            f"digest topic {'set' if topic.digest else 'missing'}"
        )  # fmt: skip
        role = "gets alerts" if chat in tg.recipient_chats else "commands only"
        print(f"  chat {number}: {role}; {topics}")
    return 0


def _folder_for(config: VidetteConfig, clip: Path) -> ClipFolderConfig:
    for folder in config.clip_folders:
        if clip.is_relative_to(folder.path.expanduser().resolve()):
            return folder.model_copy(update={"path": folder.path.expanduser().resolve()})
    root = clip.parent.parent if clip.parent.name == "clips" else clip.parent
    meta = load_meta(clip.with_suffix(".json"))
    return ClipFolderConfig(path=root, camera=meta.camera if meta else "camera")


async def _noop(_kind: str, _payload: dict[str, Any]) -> None:
    return None


async def _try(config: VidetteConfig, clip: Path) -> int:
    if not clip.is_file():
        print(f"error: {clip} does not exist", file=sys.stderr)
        return 2
    folder = _folder_for(config, clip)
    incident = clip_incident(folder, clip)
    db = Database(config.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    service: TelegramService | None = None
    clients: list[VisionClient] = []
    try:
        intake = EventIntake(db, bus, media_dir=config.storage.media_dir)
        row = await intake.handle(incident_topic(Phase.closed), as_payload(incident))
        if row is None:
            print("error: the clip did not become an event (see the log)", file=sys.stderr)
            return 1
        await db.update_event(row.id, state="observed")  # judged again on every try
        print(f"event    {row.id} ({incident.camera}, {clip.name})")

        people = None
        store = engine = None
        if config.people.enabled:
            try:
                people = check_for(config.people, download=False, say=lambda _l: None)
                store, engine = people.store, people.engine
            except (StoreError, ModelError, EngineUnavailableError) as exc:
                print(f"people   off for this try ({exc})")
        stored = parse_choice(await db.get_meta(BACKEND_META_KEY))
        backend = effective_backend(config, stored)

        async def resolver() -> VlmBackend:
            return backend

        def judges(chosen: VlmBackend) -> VlmJudge:
            client = make_client(endpoint_for(config, chosen), ledger=MetaLedger(db))
            clients.append(client)
            return vlm_judge(config, chosen, client)

        if backend is not VlmBackend.none:
            endpoint = endpoint_for(config, backend)
            print(f"judge    {backend.value}: {endpoint.host} (timeout {endpoint.timeout_s:.0f} s)")
        worker = VerdictWorker(
            config, bus, db, emit=_noop, backend=resolver,
            judges=lambda chosen: routed(config, chosen, judges),
            media_dir=config.storage.media_dir, max_age_s=math.inf, people=people,
        )  # fmt: skip
        judged = await worker.handle(incident)
        if await worker.drain_second_opinions():  # both judges (ADR-0027): the test shows both
            judged = await db.get_event(row.id)
        row = judged or await db.get_event(row.id)
        assert row is not None
        print(f"verdict  {row.state}: {row.summary or 'no summary'}")
        service = TelegramService(
            config, db, bus, emit=_noop, people_store=store, face_engine=engine
        )
        sent = await service.notify_event(row, test=True)
        if not sent:
            print("error: nothing was sent (see telegram errors above)", file=sys.stderr)
            if service.status.last_error:
                print(f"  {service.status.last_error}", file=sys.stderr)
            return 1
        print(f"sent     {len(sent)} test alert(s) with buttons; `vidette serve` answers them")
        return 0
    finally:
        for client in clients:
            await client.aclose()
        if service is not None:
            await service.api.aclose()
        await db.close()
