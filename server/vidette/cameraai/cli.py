"""`vidette camera setup-reolink`: prepare a new Reolink camera (vidette.cameraai.setup)."""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

from vidette.cameraai.reolink import CameraApiError, ReolinkApi, credentials_from_file
from vidette.cameraai.setup import SetupOptions, parse_region, setup_reolink
from vidette.ffmpeg import MediaToolError


def add_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="camera_command", required=True)
    reolink = actions.add_parser(
        "setup-reolink",
        help="turn on RTSP/ONVIF, read the camera, sweep the focus, write the URL files "
        "and print the collector command (--dry-run: read only)",
    )
    reolink.add_argument("--ip", required=True, help="the camera's LAN address")
    reolink.add_argument("--name", required=True, help="camera name, e.g. front_door")
    reolink.add_argument(
        "--credentials-file", type=Path, default=Path("~/.config/vidette/reolink.env"),
        help="KEY=VALUE file with REOLINK_USER and REOLINK_PASS (chmod 600)",
    )  # fmt: skip
    reolink.add_argument("--username-key", default="REOLINK_USER")
    reolink.add_argument("--password-key", default="REOLINK_PASS")
    reolink.add_argument("--url-dir", type=Path, default=Path("~/.config/vidette"))
    reolink.add_argument("--dataset-root", type=Path, default=Path("~/vidette-data"))
    reolink.add_argument("--zoom", type=int, default=None, help="zoom position to set first")
    reolink.add_argument(
        "--focus-region", default=None, metavar="X,Y,W,H",
        help="sweep the focus for this part of the frame (fractions, as the camera sends "
        "it, before --rotate), e.g. the far end of a driveway; omitted: focus untouched",
    )  # fmt: skip
    reolink.add_argument("--focus-step", type=int, default=8)
    reolink.add_argument("--focus-spread", type=int, default=2, help="steps on each side")
    reolink.add_argument("--rotate", type=int, choices=(0, 90, 180, 270), default=0)
    reolink.add_argument("--rtsp-port", type=int, default=554)
    reolink.add_argument("--dry-run", action="store_true", help="read only: change nothing")
    reolink.add_argument("--force", action="store_true", help="replace existing URL files")


def run(args: argparse.Namespace) -> int:
    if not re.match(r"^[A-Za-z0-9_-]+$", args.name):
        print("error: --name takes letters, digits, '_' and '-'", file=sys.stderr)
        return 2
    try:
        region = parse_region(args.focus_region) if args.focus_region else None
        credentials = credentials_from_file(
            args.credentials_file, username_key=args.username_key, password_key=args.password_key
        )
    except (ValueError, CameraApiError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    options = SetupOptions(
        name=args.name, host=args.ip, rtsp_port=args.rtsp_port, url_dir=args.url_dir,
        credentials_file=args.credentials_file, dataset_root=args.dataset_root,
        zoom=args.zoom, focus_region=region, focus_spread=args.focus_spread,
        focus_step=args.focus_step, rotate=args.rotate, dry_run=args.dry_run, force=args.force,
    )  # fmt: skip

    async def main() -> int:
        api = ReolinkApi(args.ip, credentials)
        try:
            await setup_reolink(api, credentials, options)
        finally:
            await api.aclose()
        return 0

    try:
        return asyncio.run(main())
    except (CameraApiError, MediaToolError, FileExistsError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
