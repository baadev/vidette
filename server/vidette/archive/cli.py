"""`vidette archive`: the encrypted off-site copy of the clips (docs/archive.md).

    vidette archive keygen                     a key pair; the private key stays here (0600)
    vidette archive check                      config, age, key, target: room, days, imports
    vidette archive sync [--now] [--dry-run]   one run now (--now: also outside the window)
    vidette archive sync --early               an early run if a folder calls for one now
                                               (ADR-0039): copy, then make room there
    vidette archive list                       what the target holds, by camera and day
    vidette archive put PATH --name NAME [--delete]
                                               a folder into kept/NAME, read back, then
                                               (with --delete) deleted here
    vidette archive restore CAMERA DAY --to DIR [--clip ID]
    vidette archive restore --kept NAME --to DIR
    vidette archive vacation on|off|status     keep everything while away

Only the `storage`, `clip_folders`, `managed_cameras`, `people` and `archive` sections of
the server's config are read: no bot token or model key is needed here.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml
from pydantic import ValidationError

from vidette.archive.engine import Archiver, datasets, read_state, recipient_of
from vidette.archive.pack import find_age, find_keygen
from vidette.archive.pressure import pressures
from vidette.archive.target import ArchiveError, parse_target
from vidette.collect.prune import default_serve_config
from vidette.core.config import VidetteConfig, _interpolate_node
from vidette.paths import private_dir
from vidette.units import format_size, parse_size
from vidette.vacation import read_vacation, set_vacation, vacation_path

SECTIONS = ("storage", "clip_folders", "managed_cameras", "people", "archive")
DEFAULT_KEY = Path("~/.config/vidette/archive.key")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=None,
                        help="the server's config (default $VIDETTE_CONFIG, then "
                        "~/.config/vidette/vidette.yaml)")  # fmt: skip
    actions = parser.add_subparsers(dest="archive_command", required=True)
    keygen = actions.add_parser("keygen", help="create an age key pair for the archive")
    keygen.add_argument("--out", type=Path, default=DEFAULT_KEY, help="the private key file")
    actions.add_parser("check", help="config, age, key and target: what would happen")
    sync = actions.add_parser("sync", help="one archive run now")
    sync.add_argument("--now", action="store_true", help="also outside archive.window")
    sync.add_argument("--dry-run", action="store_true", help="count, copy and delete nothing")
    sync.add_argument("--early", action="store_true",
                      help="run only if a folder is near its cap or its disk near the floor, "
                      "then make room there (as vidette serve does by itself)")  # fmt: skip
    actions.add_parser("list", help="what the target holds")
    put = actions.add_parser("put", help="a folder into kept/NAME, verified, kept until "
                             "deleted by hand")  # fmt: skip
    put.add_argument("path", type=Path)
    put.add_argument("--name", required=True, help="letters, digits, '.', '_' and '-'")
    put.add_argument("--part-size", default="1GB", help="the folder goes in parts this big")
    put.add_argument("--identity", type=Path, default=None,
                     help="the private key, to read the copy back (default "
                     "archive.identity_file)")  # fmt: skip
    put.add_argument(
        "--delete",
        action="store_true",
        help="delete the folder here once every file read back matched",
    )
    restore = actions.add_parser("restore", help="decrypt copies into a folder")
    restore.add_argument("camera", nargs="?", default=None)
    restore.add_argument("day", nargs="?", default=None, help="YYYY-MM-DD")
    restore.add_argument("--clip", default=None, help="only this clip id")
    restore.add_argument("--kept", default=None, help="an import (kept/NAME) instead")
    restore.add_argument("--to", type=Path, required=True)
    restore.add_argument("--identity", type=Path, default=None)
    vacation = actions.add_parser("vacation", help="keep everything while away")
    vacation.add_argument("state", choices=("on", "off", "status"))


def archive_config(path: Path | None) -> VidetteConfig:
    """The sections the archive needs, `${VAR}`s filled from the environment."""
    found = path.expanduser() if path is not None else default_serve_config()
    if found is None:
        raise ArchiveError("no config: pass --config or set $VIDETTE_CONFIG")
    try:
        raw = yaml.safe_load(found.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ArchiveError(f"cannot read {found}: {exc}") from None
    if not isinstance(raw, dict):
        raise ArchiveError(f"{found} is not a vidette config")
    picked = {key: raw[key] for key in SECTIONS if raw.get(key) is not None}
    missing: set[str] = set()
    filled = _interpolate_node(picked, os.environ, missing)
    if missing:
        raise ArchiveError(f"{found}: unset environment variables: {', '.join(sorted(missing))}")
    try:
        return VidetteConfig.model_validate(filled)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise ArchiveError(f"{found}: {where}: {first['msg']}") from None


def run(args: argparse.Namespace) -> int:
    try:
        if args.archive_command == "keygen":
            return _keygen(args.out)
        config = archive_config(args.config)
        if args.archive_command == "vacation":
            return _vacation(config, args.state)
        if not config.archive.target:
            raise ArchiveError("archive.target is not set (docs/archive.md)")
        archiver = Archiver(config)
        if args.archive_command == "check":
            return _check(config, archiver)
        if args.archive_command == "sync":
            pressure = None
            if args.early:
                started = read_state(config).get("started")
                since = float(started) if isinstance(started, int | float) else 0.0
                pressure = pressures(config, time.time(), since=since)
                if not pressure:
                    print("no folder is near its cap or its disk near the floor: nothing to do")
                    return 0
                for one in pressure:
                    print(f"early: {one.line()}")
            report = archiver.run(ignore_window=args.now, dry_run=args.dry_run,
                                  pressure=pressure)  # fmt: skip
            print(("dry run · " if args.dry_run else "") + report.line())
            for note in report.notes:
                print(f"  note: {note}")
            return 1 if report.error else 0
        if args.archive_command == "list":
            return _list(archiver)
        if args.archive_command == "put":
            identity = args.identity or config.archive.identity_file
            print(f"copying {args.path} to {archiver.target.label} kept/{args.name}")
            archiver.put(args.path, args.name, part_size=parse_size(args.part_size),
                         identity=identity, delete=args.delete)  # fmt: skip
            return 0
        if args.archive_command == "restore":
            identity = args.identity or config.archive.identity_file
            if args.kept:
                folder = f"kept/{args.kept}"
            elif args.camera and args.day:
                folder = f"{args.camera}/{args.day}"
            else:
                raise ArchiveError("restore needs CAMERA DAY or --kept NAME")
            count = archiver.restore(folder, args.to.expanduser(), identity=identity,
                                     only=args.clip)  # fmt: skip
            print(f"restored {count} object(s) from {folder} into {args.to}")
            return 0 if count else 1
    except ArchiveError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


def _keygen(out: Path) -> int:
    path = out.expanduser()
    if path.exists():
        raise ArchiveError(f"{path} exists; a new key could not read the old copies")
    keygen = find_keygen(find_age())
    private_dir(path.parent)
    old = os.umask(0o077)
    try:
        done = subprocess.run([keygen, "-o", str(path)], capture_output=True, text=True)
    finally:
        os.umask(old)
    if done.returncode != 0:
        raise ArchiveError(f"age-keygen failed: {done.stderr.strip()}")
    path.chmod(0o600)
    public = subprocess.run([keygen, "-y", str(path)], capture_output=True, text=True,
                            check=False).stdout.strip()  # fmt: skip
    print(f"private key: {path} (0600; it never leaves this machine)")
    print("Keep a copy of it somewhere safe and offline: without it the archive cannot be read.")
    print("For the config:")
    print("  archive:")
    print(f"    recipient: {public}")
    print(f"    identity_file: {out}")
    return 0


def _vacation(config: VidetteConfig, state: str) -> int:
    path = vacation_path(config.storage.database)
    if state != "status":
        set_vacation(path, state == "on", by="cli")
    vacation = read_vacation(path)
    if vacation is None:
        print("not on vacation: the usual retention applies")
    else:
        since = datetime.fromtimestamp(vacation.since).strftime("%Y-%m-%d %H:%M")
        print(f"on vacation since {since} ({vacation.by}): nothing is deleted, the archive "
              f"copies every {config.archive.vacation_every}")  # fmt: skip
    return 0


def _check(config: VidetteConfig, archiver: Archiver) -> int:
    archive = config.archive
    problems = 0
    print(f"target    {archiver.target.label}")
    if archive.encrypt:
        print(f"age       {archiver.age}")
        print(f"recipient {recipient_of(archive)}")
        identity = archive.identity_file
        if identity is not None:
            key = identity.expanduser()
            if not key.is_file():
                print(f"identity  {key} is missing: restore will not work")
                problems += 1
            else:
                mode = key.stat().st_mode & 0o777
                public = subprocess.run(
                    [find_keygen(archiver.age or "age"), "-y", str(key)],
                    capture_output=True, text=True, check=False,
                ).stdout.strip()  # fmt: skip
                match = "matches" if public == recipient_of(archive) else "DOES NOT match"
                print(f"identity  {key} (mode {mode:o}) {match} the recipient")
                problems += public != recipient_of(archive) or mode & 0o077 != 0
    else:
        print("encrypt   off: the target can read every clip")
    space = archiver.target.space()
    print(f"room      {format_size(space.free_bytes)} free there (kept above {archive.min_free})")
    days = archiver.target.days()
    print(f"there     {len(days)} day folder(s), "
          f"{format_size(sum(d.bytes for d in days))}")  # fmt: skip
    for kept in archiver.target.kept():
        print(f"kept      {kept.day}: {format_size(kept.bytes)}")
    for ds in datasets(config):
        print(f"dataset   {ds.camera}: {ds.path}")
    print(f"window    {archive.window} at {archive.bandwidth}/s; keep {archive.keep_days} "
          f"day(s) there, {archive.keep_local} here")  # fmt: skip
    early = archive.early
    if early.enabled:
        print(f"early     past {early.high_water:.0%} of a collector's --max-size (room down "
              f"to {early.low_water:.0%}), under its --min-free + {early.disk_margin} free, "
              f"or a lost clip; at most every {early.every}")  # fmt: skip
    else:
        print("early     off: only the night window")
    state = read_state(config)
    started = state.get("started")
    since = float(started) if isinstance(started, int | float) else 0.0
    for one in pressures(config, time.time(), since=since) if early.enabled else []:
        print(f"pressure  {one.line()}")
    vacation = read_vacation(vacation_path(config.storage.database))
    if vacation is not None:
        print("vacation  on: nothing is deleted")
    last = state.get("last")
    if isinstance(last, dict):
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(last.get("started") or 0)))
        print(f"last run  {when}: copied {last.get('copied')}, failed {last.get('failed')}, "
              f"error {last.get('error') or '-'}")  # fmt: skip
    return 1 if problems else 0


def _list(archiver: Archiver) -> int:
    for day in sorted(archiver.target.days(), key=lambda d: (d.camera, d.day)):
        print(f"{day.camera:<16} {day.day}  {format_size(day.bytes)}")
    for kept in archiver.target.kept():
        print(f"{'kept':<16} {kept.day}  {format_size(kept.bytes)}")
    return 0


__all__ = ["add_arguments", "archive_config", "find_age", "parse_target", "run"]
